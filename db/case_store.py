"""
Case store: the persistent state layer for Threshold.

Every case (invoice being processed) lives here, along with a full
append-only event log. This is what makes the agent resumable (kill it
mid-run, restart, nothing is lost or double-processed) and auditable
(reconstruct exactly what happened for any case, in order).

Design choices worth noting in a README / demo:
- SQLite chosen deliberately for simplicity + easy inspection (`sqlite3 db.file`)
  over a "real" database - this isn't a scaling bottleneck at this stage,
  and the schema/queries would port cleanly to Postgres later.
- Idempotency keys are enforced at the storage layer, not just in agent
  logic - so even a buggy agent can't double-resolve a case.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

SCHEMA_PATH = Path(__file__).parent / "schema.sql"

VALID_STATUSES = {
    "new", "matching", "classifying", "in_review",
    "resolved_auto", "escalated", "resolved_human", "closed",
}

VALID_EXCEPTION_TYPES = {
    "none", "price_mismatch", "qty_mismatch", "missing_po",
    "duplicate", "vendor_mismatch", "unreceived_goods",
    "malformed_data", "other",
}

VALID_EVENT_TYPES = {
    "tool_call", "tool_result", "agent_decision",
    "escalation", "human_action", "error", "status_change",
}


class IdempotencyError(Exception):
    """Raised when an action is attempted more than once for the same case."""


class InvalidStateError(Exception):
    """Raised on invalid status/exception_type values or bad transitions."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_case_id() -> str:
    return f"case_{uuid.uuid4().hex[:12]}"


@dataclass
class Case:
    id: str
    invoice_id: str
    vendor_name: Optional[str]
    po_number: Optional[str]
    invoice_amount: Optional[float]
    status: str
    exception_type: Optional[str]
    confidence: Optional[float]
    resolution: Optional[str]
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Case":
        return cls(**{k: row[k] for k in row.keys()})


@dataclass
class CaseEvent:
    id: int
    case_id: str
    event_type: str
    payload: dict[str, Any]
    timestamp: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "CaseEvent":
        return cls(
            id=row["id"],
            case_id=row["case_id"],
            event_type=row["event_type"],
            payload=json.loads(row["payload"]),
            timestamp=row["timestamp"],
        )


class CaseStore:
    """Thin, explicit wrapper around SQLite. No ORM magic on purpose -
    every query here is something you could paste into a sqlite3 shell
    to debug a case by hand."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_PATH.read_text())

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------------------------------------------------------------
    # Case CRUD
    # ---------------------------------------------------------------

    def create_case(
        self,
        invoice_id: str,
        vendor_name: Optional[str] = None,
        po_number: Optional[str] = None,
        invoice_amount: Optional[float] = None,
    ) -> Case:
        case_id = new_case_id()
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO cases
                    (id, invoice_id, vendor_name, po_number, invoice_amount,
                     status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'new', ?, ?)
                """,
                (case_id, invoice_id, vendor_name, po_number, invoice_amount, now, now),
            )
        self.log_event(case_id, "status_change", {"from": None, "to": "new"})
        return self.get_case(case_id)

    def get_case(self, case_id: str) -> Case:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
        if row is None:
            raise KeyError(f"No such case: {case_id}")
        return Case.from_row(row)

    def list_cases(self, status: Optional[str] = None) -> list[Case]:
        query = "SELECT * FROM cases"
        params: tuple = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status,)
        query += " ORDER BY created_at DESC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [Case.from_row(r) for r in rows]

    def update_case(
        self,
        case_id: str,
        *,
        status: Optional[str] = None,
        exception_type: Optional[str] = None,
        confidence: Optional[float] = None,
        resolution: Optional[str] = None,
    ) -> Case:
        if status is not None and status not in VALID_STATUSES:
            raise InvalidStateError(f"Invalid status: {status}")
        if exception_type is not None and exception_type not in VALID_EXCEPTION_TYPES:
            raise InvalidStateError(f"Invalid exception_type: {exception_type}")

        current = self.get_case(case_id)
        fields, params = [], []

        if status is not None and status != current.status:
            fields.append("status = ?")
            params.append(status)
            self.log_event(case_id, "status_change", {"from": current.status, "to": status})
        if exception_type is not None:
            fields.append("exception_type = ?")
            params.append(exception_type)
        if confidence is not None:
            fields.append("confidence = ?")
            params.append(confidence)
        if resolution is not None:
            fields.append("resolution = ?")
            params.append(resolution)

        if not fields:
            return current

        fields.append("updated_at = ?")
        params.append(_now())
        params.append(case_id)

        with self._connect() as conn:
            conn.execute(f"UPDATE cases SET {', '.join(fields)} WHERE id = ?", params)
        return self.get_case(case_id)

    # ---------------------------------------------------------------
    # Event log
    # ---------------------------------------------------------------

    def log_event(self, case_id: str, event_type: str, payload: dict[str, Any]) -> None:
        if event_type not in VALID_EVENT_TYPES:
            raise InvalidStateError(f"Invalid event_type: {event_type}")
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO case_events (case_id, event_type, payload, timestamp) "
                "VALUES (?, ?, ?, ?)",
                (case_id, event_type, json.dumps(payload), _now()),
            )

    def get_events(self, case_id: str) -> list[CaseEvent]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM case_events WHERE case_id = ? ORDER BY id ASC",
                (case_id,),
            ).fetchall()
        return [CaseEvent.from_row(r) for r in rows]

    # ---------------------------------------------------------------
    # Idempotency
    # ---------------------------------------------------------------

    def claim_idempotency_key(self, key: str, case_id: str, action: str) -> None:
        """Must be called before any side-effecting action. Raises
        IdempotencyError if this exact action has already been performed
        for this case - this is what prevents double-resolving a case
        or double-sending a vendor email on retry/crash-recovery."""
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO idempotency_keys (key, case_id, action, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (key, case_id, action, _now()),
                )
        except sqlite3.IntegrityError as e:
            raise IdempotencyError(
                f"Action '{action}' already performed for case {case_id} (key={key})"
            ) from e

    def has_idempotency_key(self, key: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM idempotency_keys WHERE key = ?", (key,)
            ).fetchone()
        return row is not None

    # ---------------------------------------------------------------
    # Metrics (used by the observability layer in a later phase)
    # ---------------------------------------------------------------

    def status_counts(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) as n FROM cases GROUP BY status"
            ).fetchall()
        return {r["status"]: r["n"] for r in rows}
