"""
Mock ERP system.

This simulates the "system of record" the agent has to check invoices
against - vendors, purchase orders, and invoice history. It's built as
an in-process class with a clean method interface (get_purchase_order,
search_purchase_orders, etc.) so that:

  1. It can be used directly in Phase 1-3 without any network dependency.
  2. In a later phase it can be wrapped behind a thin FastAPI service
     with the exact same method signatures becoming HTTP endpoints -
     this keeps the "tool call to an external system" boundary honest
     even though it's in-process for now.

Every lookup method here deliberately mirrors the kind of thing that
fails in production: not-found, ambiguous matches, closed POs, etc.
The agent's tools (built in Phase 2) will have to handle all of these.
"""

from __future__ import annotations

import random
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors (
    vendor_id   TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    bank_last4  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS purchase_orders (
    po_number       TEXT PRIMARY KEY,
    vendor_id       TEXT NOT NULL REFERENCES vendors(vendor_id),
    description     TEXT,
    unit_price      REAL NOT NULL,
    quantity        INTEGER NOT NULL,
    total_amount    REAL NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('open', 'closed', 'cancelled')),
    goods_received  INTEGER NOT NULL DEFAULT 0  -- 0/1 boolean
);

CREATE TABLE IF NOT EXISTS invoice_history (
    invoice_number  TEXT NOT NULL,
    vendor_id       TEXT NOT NULL REFERENCES vendors(vendor_id),
    amount          REAL NOT NULL,
    po_number       TEXT,
    processed_at    TIMESTAMP NOT NULL,
    PRIMARY KEY (invoice_number, vendor_id)
);
"""


@dataclass
class Vendor:
    vendor_id: str
    name: str
    bank_last4: str


@dataclass
class PurchaseOrder:
    po_number: str
    vendor_id: str
    description: str
    unit_price: float
    quantity: int
    total_amount: float
    status: str
    goods_received: bool


@dataclass
class InvoiceHistoryEntry:
    invoice_number: str
    vendor_id: str
    amount: float
    po_number: Optional[str]
    processed_at: str


class NotFoundError(Exception):
    pass


class MockERP:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---------------------------------------------------------------
    # Vendors
    # ---------------------------------------------------------------

    def add_vendor(self, vendor_id: str, name: str, bank_last4: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO vendors (vendor_id, name, bank_last4) VALUES (?, ?, ?)",
                (vendor_id, name, bank_last4),
            )

    def get_vendor(self, vendor_id: str) -> Vendor:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM vendors WHERE vendor_id = ?", (vendor_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"No such vendor: {vendor_id}")
        return Vendor(**dict(row))

    def find_vendor_by_name(self, name: str) -> Optional[Vendor]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM vendors WHERE lower(name) = lower(?)", (name,)
            ).fetchone()
        return Vendor(**dict(row)) if row else None

    # ---------------------------------------------------------------
    # Purchase orders
    # ---------------------------------------------------------------

    def add_purchase_order(self, po: PurchaseOrder) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO purchase_orders
                    (po_number, vendor_id, description, unit_price, quantity,
                     total_amount, status, goods_received)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (po.po_number, po.vendor_id, po.description, po.unit_price,
                 po.quantity, po.total_amount, po.status, int(po.goods_received)),
            )

    def get_purchase_order(self, po_number: str) -> PurchaseOrder:
        """Raises NotFoundError if the PO doesn't exist - the agent's tool
        wrapper is responsible for catching this and treating it as a
        'missing_po' signal rather than crashing."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM purchase_orders WHERE po_number = ?", (po_number,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"No such purchase order: {po_number}")
        d = dict(row)
        d["goods_received"] = bool(d["goods_received"])
        return PurchaseOrder(**d)

    def search_purchase_orders(
        self,
        vendor_name: Optional[str] = None,
        amount_min: Optional[float] = None,
        amount_max: Optional[float] = None,
        status: Optional[str] = None,
    ) -> list[PurchaseOrder]:
        """Used when an invoice arrives without a PO number - the agent
        tries to find a likely match instead of immediately escalating."""
        query = """
            SELECT po.* FROM purchase_orders po
            JOIN vendors v ON v.vendor_id = po.vendor_id
            WHERE 1=1
        """
        params: list = []
        if vendor_name is not None:
            query += " AND lower(v.name) = lower(?)"
            params.append(vendor_name)
        if amount_min is not None:
            query += " AND po.total_amount >= ?"
            params.append(amount_min)
        if amount_max is not None:
            query += " AND po.total_amount <= ?"
            params.append(amount_max)
        if status is not None:
            query += " AND po.status = ?"
            params.append(status)

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        results = []
        for row in rows:
            d = dict(row)
            d["goods_received"] = bool(d["goods_received"])
            results.append(PurchaseOrder(**d))
        return results

    # ---------------------------------------------------------------
    # Invoice history (for duplicate detection)
    # ---------------------------------------------------------------

    def record_invoice(self, entry: InvoiceHistoryEntry) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO invoice_history
                    (invoice_number, vendor_id, amount, po_number, processed_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (entry.invoice_number, entry.vendor_id, entry.amount,
                 entry.po_number, entry.processed_at),
            )

    def find_duplicate(
        self, invoice_number: str, vendor_id: str
    ) -> Optional[InvoiceHistoryEntry]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM invoice_history WHERE invoice_number = ? AND vendor_id = ?",
                (invoice_number, vendor_id),
            ).fetchone()
        return InvoiceHistoryEntry(**dict(row)) if row else None


# =====================================================================
# Seed data
# =====================================================================

VENDORS = [
    ("V001", "Acme Office Supplies", "4471"),
    ("V002", "Northwind Logistics", "9012"),
    ("V003", "Blue Ridge Manufacturing", "2288"),
    ("V004", "Summit IT Services", "6603"),
    ("V005", "Cascade Facilities Group", "3157"),
]

PO_DESCRIPTIONS = [
    "Office furniture - Q3 restock",
    "Freight services - monthly contract",
    "Precision components - batch 14",
    "Managed IT support - annual",
    "HVAC maintenance - quarterly",
]


def seed_erp(erp: MockERP, num_purchase_orders: int = 40, seed: int = 42) -> None:
    """Populates the mock ERP with realistic vendors and purchase orders.
    Deterministic given `seed`, so test runs are reproducible."""
    rng = random.Random(seed)

    for vendor_id, name, bank_last4 in VENDORS:
        erp.add_vendor(vendor_id, name, bank_last4)

    for i in range(num_purchase_orders):
        vendor_id, _, _ = VENDORS[i % len(VENDORS)]
        unit_price = round(rng.uniform(15, 500), 2)
        quantity = rng.randint(1, 200)
        po = PurchaseOrder(
            po_number=f"PO-{2026}{i:04d}",
            vendor_id=vendor_id,
            description=PO_DESCRIPTIONS[i % len(PO_DESCRIPTIONS)],
            unit_price=unit_price,
            quantity=quantity,
            total_amount=round(unit_price * quantity, 2),
            status=rng.choice(["open", "open", "open", "closed"]),
            goods_received=rng.random() > 0.3,
        )
        erp.add_purchase_order(po)
