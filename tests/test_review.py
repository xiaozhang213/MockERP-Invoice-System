"""
Phase 4 human review tests.

Run with: python3 tests/test_review.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from db.case_store import CaseStore
from cli.review import get_review_queue, build_case_trace, resolve_case_by_human, queue_summary


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_queue_only_shows_escalated():
    print("== get_review_queue ==")
    with tempfile.TemporaryDirectory() as tmp:
        store = CaseStore(Path(tmp) / "cases.db")

        c1 = store.create_case(invoice_id="INV-1", vendor_name="Acme", invoice_amount=100.0)
        c2 = store.create_case(invoice_id="INV-2", vendor_name="Acme", invoice_amount=9000.0)
        c3 = store.create_case(invoice_id="INV-3", vendor_name="Acme", invoice_amount=50.0)

        store.update_case(c1.id, status="resolved_auto")
        store.update_case(c2.id, status="escalated")
        store.update_case(c3.id, status="escalated")

        queue = get_review_queue(store)
        queue_ids = {c.id for c in queue}

        _assert(queue_ids == {c2.id, c3.id}, "queue should only contain escalated cases")
        _assert(c1.id not in queue_ids, "resolved_auto case must not appear in review queue")
        print(f"  queue correctly contains {len(queue)} escalated case(s), excludes resolved_auto")
    print("  PASS\n")


def test_trace_is_readable():
    print("== build_case_trace ==")
    with tempfile.TemporaryDirectory() as tmp:
        store = CaseStore(Path(tmp) / "cases.db")
        case = store.create_case(invoice_id="INV-1", vendor_name="Acme", po_number="PO-1", invoice_amount=9000.0)

        store.log_event(case.id, "tool_call", {"tool": "get_purchase_order", "input": {"po_number": "PO-1"}})
        store.log_event(case.id, "tool_result", {"tool": "get_purchase_order",
                                                  "result": {"success": True, "data": {"total_amount": 9000.0}}})
        store.log_event(case.id, "escalation", {"reason": "Amount exceeds ceiling", "confidence": 0.9})

        trace = build_case_trace(store, case.id)
        summaries = [t.summary for t in trace]

        _assert(any("Called get_purchase_order" in s for s in summaries), "expected tool_call summary")
        _assert(any("succeeded" in s for s in summaries), "expected tool_result summary")
        _assert(any("escalated" in s.lower() for s in summaries), "expected escalation summary")
        print(f"  trace has {len(trace)} readable lines, e.g.: {summaries[-1]}")
    print("  PASS\n")


def test_human_resolve_happy_path_and_idempotency():
    print("== resolve_case_by_human ==")
    with tempfile.TemporaryDirectory() as tmp:
        store = CaseStore(Path(tmp) / "cases.db")
        case = store.create_case(invoice_id="INV-1", vendor_name="Acme", invoice_amount=9000.0)
        store.update_case(case.id, status="escalated")

        result = resolve_case_by_human(store, case.id, "approve", "Confirmed with procurement, goods received.")
        _assert(result.success, f"expected success, got {result.to_dict()}")
        _assert(store.get_case(case.id).status == "resolved_human", "expected resolved_human status")
        print("  human resolution succeeded, case status = resolved_human")

        # double-resolve should be blocked
        result = resolve_case_by_human(store, case.id, "approve", "duplicate submit")
        _assert(not result.success and result.error.type == "idempotency_conflict",
                "expected idempotency_conflict on double human-resolve")
        print("  duplicate human resolution correctly rejected (idempotency_conflict)")

        events = store.get_events(case.id)
        human_actions = [e for e in events if e.event_type == "human_action"]
        _assert(len(human_actions) == 1, "expected exactly one human_action logged")
        print("  audit trail correctly shows exactly one human_action event")
    print("  PASS\n")


def test_cannot_resolve_non_escalated_case():
    print("== resolve_case_by_human rejects non-escalated cases ==")
    with tempfile.TemporaryDirectory() as tmp:
        store = CaseStore(Path(tmp) / "cases.db")
        case = store.create_case(invoice_id="INV-1", vendor_name="Acme", invoice_amount=100.0)
        # still status 'new' - never escalated

        result = resolve_case_by_human(store, case.id, "approve", "trying to skip the queue")
        _assert(not result.success and result.error.type == "invalid_input",
                "expected invalid_input for resolving a non-escalated case")
        print("  correctly rejected: cannot human-resolve a case that was never escalated")

        result = resolve_case_by_human(store, "case_does_not_exist", "approve", "notes")
        _assert(not result.success and result.error.type == "not_found", "expected not_found")
        print("  correctly rejected: unknown case_id")

        result = resolve_case_by_human(store, case.id, "bogus_decision", "notes")
        _assert(not result.success and result.error.type == "invalid_input", "expected invalid_input for bad decision")
        print("  correctly rejected: invalid decision value")
    print("  PASS\n")


def test_queue_summary():
    print("== queue_summary ==")
    with tempfile.TemporaryDirectory() as tmp:
        store = CaseStore(Path(tmp) / "cases.db")
        for i in range(3):
            c = store.create_case(invoice_id=f"INV-{i}", vendor_name="Acme", invoice_amount=10.0)
            if i == 0:
                store.update_case(c.id, status="resolved_auto")
            elif i == 1:
                store.update_case(c.id, status="escalated")

        summary = queue_summary(store)
        _assert(summary.get("new") == 1 and summary.get("escalated") == 1 and summary.get("resolved_auto") == 1,
                f"unexpected summary: {summary}")
        print(f"  summary correct: {summary}")
    print("  PASS\n")


if __name__ == "__main__":
    test_queue_only_shows_escalated()
    test_trace_is_readable()
    test_human_resolve_happy_path_and_idempotency()
    test_cannot_resolve_non_escalated_case()
    test_queue_summary()
    print("All Phase 4 review tests passed.")
