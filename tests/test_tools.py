"""
Phase 2 tool tests.

Structured in three tiers per tool, matching the project plan's
instruction to "deliberately test failure paths, not just happy path":
  1. Happy path
  2. Injected transient failures (timeout, rate_limited)
  3. Guardrail / idempotency enforcement (for side-effecting tools)

Run with: python3 tests/test_tools.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from db.case_store import CaseStore
from mock_erp.erp import MockERP, seed_erp
from tools.envelope import ToolResult
from tools.failures import FailureInjector
from tools import erp_tools, case_tools
from tools.guardrails import (
    check_auto_resolve_allowed,
    AUTO_RESOLVE_DOLLAR_CEILING,
    MIN_CONFIDENCE_FOR_AUTO_RESOLVE,
)


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_get_purchase_order():
    print("== get_purchase_order ==")
    with tempfile.TemporaryDirectory() as tmp:
        erp = MockERP(Path(tmp) / "erp.db")
        seed_erp(erp, num_purchase_orders=10)
        injector = FailureInjector()

        po = erp.search_purchase_orders()[0]

        # happy path
        result = erp_tools.get_purchase_order(injector, erp, po.po_number)
        _assert(result.success, "expected success")
        _assert(result.data["po_number"] == po.po_number, "wrong PO returned")
        print(f"  happy path OK: fetched {po.po_number}")

        # not found
        result = erp_tools.get_purchase_order(injector, erp, "PO-NOPE-9999")
        _assert(not result.success and result.error.type == "not_found", "expected not_found")
        print("  not_found handled correctly")

        # invalid input
        result = erp_tools.get_purchase_order(injector, erp, "")
        _assert(not result.success and result.error.type == "invalid_input", "expected invalid_input")
        print("  invalid_input handled correctly")

        # injected timeout
        injector.force_next("get_purchase_order", "timeout")
        result = erp_tools.get_purchase_order(injector, erp, po.po_number)
        _assert(not result.success and result.error.type == "timeout" and result.error.retryable,
                "expected retryable timeout")
        print("  injected timeout handled correctly (retryable=True)")

        # confirm injector only fires once (queued, not persistent)
        result = erp_tools.get_purchase_order(injector, erp, po.po_number)
        _assert(result.success, "expected success after single injected failure clears")
        print("  injector correctly clears after one forced failure")
    print("  PASS\n")


def test_search_and_history():
    print("== search_purchase_orders / get_invoice_history ==")
    with tempfile.TemporaryDirectory() as tmp:
        erp = MockERP(Path(tmp) / "erp.db")
        seed_erp(erp, num_purchase_orders=20)
        injector = FailureInjector()

        result = erp_tools.search_purchase_orders(injector, erp, status="open")
        _assert(result.success and isinstance(result.data, list), "expected list result")
        print(f"  search OK: {len(result.data)} open POs found")

        result = erp_tools.search_purchase_orders(injector, erp, amount_min=1000, amount_max=10)
        _assert(not result.success and result.error.type == "invalid_input", "expected invalid_input for bad range")
        print("  invalid amount range rejected correctly")

        vendor = erp.get_vendor("V001")
        result = erp_tools.get_invoice_history(injector, erp, "INV-DOES-NOT-EXIST", vendor.name)
        _assert(result.success and result.data["duplicate_found"] is False, "expected no duplicate found")
        print("  duplicate check (none found) OK")

        result = erp_tools.get_invoice_history(injector, erp, "INV-1", "Nonexistent Vendor Co")
        _assert(not result.success and result.error.type == "not_found", "expected not_found for unknown vendor")
        print("  unknown vendor handled correctly")

        # injected rate limit
        injector.force_next("search_purchase_orders", "rate_limited")
        result = erp_tools.search_purchase_orders(injector, erp)
        _assert(not result.success and result.error.type == "rate_limited", "expected rate_limited")
        print("  injected rate_limited handled correctly")
    print("  PASS\n")


def test_guardrails():
    print("== guardrails.check_auto_resolve_allowed ==")

    d = check_auto_resolve_allowed("price_mismatch", 50.0, 0.95)
    _assert(d.allowed, "small, confident, allowed exception type should pass")
    print("  small/confident/eligible case: ALLOWED (correct)")

    d = check_auto_resolve_allowed("vendor_mismatch", 10.0, 0.99)
    _assert(not d.allowed, "vendor_mismatch must never auto-resolve")
    print("  vendor_mismatch at $10, 0.99 confidence: BLOCKED (correct - never-auto type)")

    d = check_auto_resolve_allowed("price_mismatch", AUTO_RESOLVE_DOLLAR_CEILING + 0.01, 0.99)
    _assert(not d.allowed, "amount above ceiling must be blocked")
    print(f"  price_mismatch above ${AUTO_RESOLVE_DOLLAR_CEILING} ceiling: BLOCKED (correct)")

    d = check_auto_resolve_allowed("price_mismatch", 10.0, MIN_CONFIDENCE_FOR_AUTO_RESOLVE - 0.01)
    _assert(not d.allowed, "confidence below minimum must be blocked")
    print(f"  confidence below {MIN_CONFIDENCE_FOR_AUTO_RESOLVE}: BLOCKED (correct)")
    print("  PASS\n")


def test_resolve_case_end_to_end():
    print("== case_tools.resolve_case (guardrails + idempotency) ==")
    with tempfile.TemporaryDirectory() as tmp:
        store = CaseStore(Path(tmp) / "cases.db")
        injector = FailureInjector()

        case = store.create_case(invoice_id="INV-1", vendor_name="Acme", po_number="PO-1", invoice_amount=42.0)

        # blocked by guardrail: never-auto exception type
        result = case_tools.resolve_case(
            injector, store, case.id,
            exception_type="vendor_mismatch", dollar_amount=42.0,
            confidence=0.99, resolution="approved", rationale="looks fine",
        )
        _assert(not result.success and result.error.type == "invalid_input", "expected guardrail block")
        print("  vendor_mismatch resolve attempt correctly BLOCKED by guardrail")
        _assert(store.get_case(case.id).status == "new", "case status should be unchanged after blocked attempt")

        # allowed: small price mismatch, high confidence
        result = case_tools.resolve_case(
            injector, store, case.id,
            exception_type="price_mismatch", dollar_amount=42.0,
            confidence=0.95, resolution="approved_within_tolerance", rationale="1.5% variance, within tolerance",
        )
        _assert(result.success, f"expected success, got {result.to_dict()}")
        _assert(store.get_case(case.id).status == "resolved_auto", "case should now be resolved_auto")
        print("  eligible price_mismatch resolved: ALLOWED, case status = resolved_auto")

        # second resolve attempt on same case -> idempotency conflict
        result = case_tools.resolve_case(
            injector, store, case.id,
            exception_type="price_mismatch", dollar_amount=42.0,
            confidence=0.95, resolution="approved_within_tolerance", rationale="retry",
        )
        _assert(not result.success and result.error.type == "idempotency_conflict",
                "expected idempotency_conflict on double resolve")
        print("  duplicate resolve_case call correctly rejected (idempotency_conflict)")

        events = store.get_events(case.id)
        event_types = [e.event_type for e in events]
        _assert("agent_decision" in event_types, "expected agent_decision events logged")
        print(f"  audit trail has {len(events)} events, including guardrail-blocked attempt")
    print("  PASS\n")


def test_flag_for_human_review_and_vendor_query():
    print("== flag_for_human_review / send_vendor_query ==")
    with tempfile.TemporaryDirectory() as tmp:
        store = CaseStore(Path(tmp) / "cases.db")
        injector = FailureInjector()
        case = store.create_case(invoice_id="INV-2", vendor_name="Acme", po_number="PO-2", invoice_amount=9000.0)

        result = case_tools.flag_for_human_review(
            injector, store, case.id, reason="Amount exceeds auto-resolve ceiling",
            confidence=0.9, suggested_action="approve if goods received"
        )
        _assert(result.success and store.get_case(case.id).status == "escalated", "expected escalation")
        print("  escalation OK, case status = escalated")

        # re-escalating is a harmless no-op, not an error
        result = case_tools.flag_for_human_review(
            injector, store, case.id, reason="re-eval", confidence=0.9, suggested_action="same as before"
        )
        _assert(result.success, "re-escalation should be a harmless no-op")
        print("  duplicate escalation handled as no-op (not an error)")

        result = case_tools.send_vendor_query(injector, store, case.id, "Can you confirm the PO reference?")
        _assert(result.success and result.data["simulated"] is True, "expected simulated send")
        print("  send_vendor_query OK (simulated, logged)")

        # second send on same case -> idempotency conflict
        result = case_tools.send_vendor_query(injector, store, case.id, "duplicate message")
        _assert(not result.success and result.error.type == "idempotency_conflict",
                "expected idempotency_conflict on duplicate vendor query")
        print("  duplicate vendor query correctly rejected (idempotency_conflict)")
    print("  PASS\n")


if __name__ == "__main__":
    test_get_purchase_order()
    test_search_and_history()
    test_guardrails()
    test_resolve_case_end_to_end()
    test_flag_for_human_review_and_vendor_query()
    print("All Phase 2 tool tests passed.")
