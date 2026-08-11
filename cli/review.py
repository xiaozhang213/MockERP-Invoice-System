"""
Human review: core logic.

Deliberately split from cli/main.py (the argparse/print layer) so every
piece of review logic - what's in the queue, how a trace is assembled,
what a human resolution actually does to a case - is unit-testable
without shelling out to a CLI process. cli/main.py should stay a thin
wrapper that just calls these functions and prints their output.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from db.case_store import Case, CaseEvent, CaseStore, IdempotencyError
from tools.envelope import ToolResult, ok, err

VALID_DECISIONS = {"approve", "reject", "override"}


def get_review_queue(store: CaseStore) -> list[Case]:
    """All cases currently sitting in 'escalated' status, oldest first -
    so a reviewer works through the backlog in the order it built up."""
    cases = store.list_cases(status="escalated")
    return sorted(cases, key=lambda c: c.created_at)


@dataclass
class TraceLine:
    timestamp: str
    event_type: str
    summary: str


def build_case_trace(store: CaseStore, case_id: str) -> list[TraceLine]:
    """Turns the raw case_events audit log into a human-readable trace -
    this is the reviewer's whole basis for trusting or overriding the
    agent, so it needs to read as a coherent story, not a dump of JSON.
    """
    events = store.get_events(case_id)
    lines: list[TraceLine] = []

    for e in events:
        summary = _summarize_event(e)
        if summary is not None:
            lines.append(TraceLine(timestamp=e.timestamp, event_type=e.event_type, summary=summary))

    return lines


def _summarize_event(e: CaseEvent) -> Optional[str]:
    p = e.payload
    if e.event_type == "status_change":
        return f"Status changed: {p.get('from')} -> {p.get('to')}"

    if e.event_type == "tool_call":
        tool = p.get("tool", "?")
        args = {k: v for k, v in p.get("input", {}).items() if k != "case_id"}
        return f"Called {tool}({_fmt_args(args)})"

    if e.event_type == "tool_result":
        tool = p.get("tool", "?")
        result = p.get("result", {})
        if result.get("success"):
            return f"  -> {tool} succeeded: {_fmt_data(result.get('data'))}"
        error = result.get("error") or {}
        return f"  -> {tool} FAILED ({error.get('type')}): {error.get('message')}"

    if e.event_type == "agent_decision":
        if p.get("blocked_by_guardrail"):
            return f"Agent attempted resolve_case - BLOCKED by guardrail: {p.get('reason')}"
        return f"Agent resolved case: {p.get('resolution')} - {p.get('rationale')}"

    if e.event_type == "escalation":
        return f"Agent escalated: {p.get('reason')} (confidence={p.get('confidence')})"

    if e.event_type == "human_action":
        return f"Human reviewer [{p.get('decision')}]: {p.get('notes')}"

    if e.event_type == "error":
        return f"System error: {p.get('reason')}"

    return f"{e.event_type}: {p}"


def _fmt_args(args: dict) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in args.items())


def _fmt_data(data) -> str:
    if data is None:
        return "(no data)"
    if isinstance(data, dict):
        return ", ".join(f"{k}={v!r}" for k, v in list(data.items())[:4])
    if isinstance(data, list):
        return f"{len(data)} result(s)"
    return str(data)


def resolve_case_by_human(
    store: CaseStore,
    case_id: str,
    decision: str,
    notes: str,
    reviewer: str = "operator",
) -> ToolResult:
    """The human equivalent of tools/case_tools.py:resolve_case - same
    idempotency discipline applies, so a double-submit (e.g. a reviewer
    accidentally hitting enter twice) can't double-process a case."""
    if decision not in VALID_DECISIONS:
        return err("invalid_input", f"decision must be one of {sorted(VALID_DECISIONS)}")
    if not notes:
        return err("invalid_input", "notes are required - the audit trail needs the reviewer's reasoning too")

    try:
        case = store.get_case(case_id)
    except KeyError:
        return err("not_found", f"No such case: {case_id}")

    if case.status == "resolved_human":
        return err("idempotency_conflict", f"Case {case_id} has already been resolved by a human")

    if case.status != "escalated":
        return err(
            "invalid_input",
            f"Case {case_id} is not awaiting review (status={case.status}); "
            f"only escalated cases can be resolved by a human.",
        )

    idem_key = f"human-resolve-{case_id}"
    try:
        store.claim_idempotency_key(idem_key, case_id, "resolve_case_by_human")
    except IdempotencyError:
        return err("idempotency_conflict", f"Case {case_id} has already been resolved by a human")

    store.update_case(case_id, status="resolved_human", resolution=decision)
    store.log_event(case_id, "human_action", {
        "decision": decision, "notes": notes, "reviewer": reviewer,
    })

    return ok({"case_id": case_id, "status": "resolved_human", "decision": decision})


def queue_summary(store: CaseStore) -> dict:
    """Aggregate counts for a dashboard-style summary line."""
    return store.status_counts()
