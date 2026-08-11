"""
Phase 3 agent loop tests.

Uses FakeLLMClient to script deterministic multi-turn conversations,
so every test runs instantly with zero network dependency and proves
the loop's control logic directly - not the underlying model's
behavior, which is out of scope for a unit test anyway.

Run with: python3 tests/test_agent_loop.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from db.case_store import CaseStore
from mock_erp.erp import MockERP, PurchaseOrder
from agent.loop import AgentLoop, TERMINAL_STATUSES
from agent.llm_client import FakeLLMClient, LLMResponse, TextBlock, ToolUseBlock


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _setup(tmp):
    store = CaseStore(Path(tmp) / "cases.db")
    erp = MockERP(Path(tmp) / "erp.db")
    erp.add_vendor("V001", "Acme Office Supplies", "4471")
    erp.add_purchase_order(PurchaseOrder(
        po_number="PO-1001", vendor_id="V001", description="Office chairs",
        unit_price=40.0, quantity=5, total_amount=200.0, status="open", goods_received=True,
    ))
    return store, erp


def test_happy_path_auto_resolve():
    print("== happy path: clean invoice -> resolve_case ==")
    with tempfile.TemporaryDirectory() as tmp:
        store, erp = _setup(tmp)

        scripted = [
            LLMResponse(
                content=[ToolUseBlock(id="t1", name="get_purchase_order", input={"po_number": "PO-1001"})],
                stop_reason="tool_use",
            ),
            LLMResponse(
                content=[ToolUseBlock(id="t2", name="resolve_case", input={
                    "case_id": "case_placeholder",  # deliberately wrong/stale - see override test below
                    "exception_type": "none",
                    "dollar_amount": 200.0,
                    "confidence": 0.98,
                    "resolution": "approved_clean_match",
                    "rationale": "Invoice matches PO exactly.",
                })],
                stop_reason="tool_use",
            ),
        ]
        llm = FakeLLMClient(scripted)
        loop = AgentLoop(store, erp, llm, max_turns=5)

        invoice = {
            "invoice_number": "INV-1", "vendor_name": "Acme Office Supplies",
            "po_number": "PO-1001", "amount": 200.0, "quantity": 5,
            "raw_text": "INVOICE\nVendor: Acme Office Supplies\nPO Reference: PO-1001\nAmount Due: $200.00",
        }
        case = loop.process_invoice(invoice)

        _assert(case.status == "resolved_auto", f"expected resolved_auto, got {case.status}")
        _assert(len(llm.calls) == 2, f"expected exactly 2 LLM calls, got {len(llm.calls)}")
        print(f"  case resolved: status={case.status}, resolution={case.resolution}")

        # verify the case_id override protection worked: the wrong
        # case_id the model sent ("case_placeholder") must never have
        # been used - the real case's status changed, not a nonexistent one
        events = store.get_events(case.id)
        override_logged = any(
            e.event_type == "tool_call" and "case_id_overridden" in e.payload for e in events
        )
        _assert(override_logged, "expected case_id override to be logged")
        print("  case_id spoofing protection verified: model's wrong case_id was overridden and logged")
    print("  PASS\n")


def test_guardrail_rejection_then_escalate():
    print("== guardrail blocks resolve_case -> agent escalates ==")
    with tempfile.TemporaryDirectory() as tmp:
        store, erp = _setup(tmp)
        erp.add_vendor("V002", "Shady Vendor LLC", "0000")

        scripted = [
            LLMResponse(
                content=[ToolUseBlock(id="t1", name="get_purchase_order", input={"po_number": "PO-1001"})],
                stop_reason="tool_use",
            ),
            # model tries to resolve a vendor_mismatch - guardrail must reject this
            LLMResponse(
                content=[ToolUseBlock(id="t2", name="resolve_case", input={
                    "case_id": "irrelevant",
                    "exception_type": "vendor_mismatch",
                    "dollar_amount": 200.0,
                    "confidence": 0.99,
                    "resolution": "approved",
                    "rationale": "seems fine",
                })],
                stop_reason="tool_use",
            ),
            # model correctly escalates after seeing the rejection
            LLMResponse(
                content=[ToolUseBlock(id="t3", name="flag_for_human_review", input={
                    "case_id": "irrelevant",
                    "reason": "Vendor on invoice does not match PO vendor; guardrail blocked auto-resolution.",
                    "confidence": 0.4,
                    "suggested_action": "Verify correct vendor with procurement before paying.",
                })],
                stop_reason="tool_use",
            ),
        ]
        llm = FakeLLMClient(scripted)
        loop = AgentLoop(store, erp, llm, max_turns=5)

        invoice = {
            "invoice_number": "INV-2", "vendor_name": "Shady Vendor LLC",
            "po_number": "PO-1001", "amount": 200.0, "quantity": 5,
            "raw_text": "INVOICE\nVendor: Shady Vendor LLC\nPO Reference: PO-1001\nAmount Due: $200.00",
        }
        case = loop.process_invoice(invoice)

        _assert(case.status == "escalated", f"expected escalated, got {case.status}")
        print(f"  case escalated correctly: status={case.status}")

        events = store.get_events(case.id)
        blocked = [e for e in events if e.event_type == "agent_decision" and e.payload.get("blocked_by_guardrail")]
        _assert(len(blocked) == 1, "expected exactly one guardrail-blocked decision logged")
        print(f"  guardrail rejection is in the audit trail: {blocked[0].payload['reason']}")
    print("  PASS\n")


def test_max_turns_forces_escalation():
    print("== model never resolves/escalates -> max_turns safety net fires ==")
    with tempfile.TemporaryDirectory() as tmp:
        store, erp = _setup(tmp)

        # model just keeps calling a harmless read tool forever, never
        # calling resolve_case or flag_for_human_review
        scripted = [
            LLMResponse(
                content=[ToolUseBlock(id=f"t{i}", name="get_purchase_order", input={"po_number": "PO-1001"})],
                stop_reason="tool_use",
            )
            for i in range(3)
        ]
        llm = FakeLLMClient(scripted)
        loop = AgentLoop(store, erp, llm, max_turns=3)

        invoice = {
            "invoice_number": "INV-3", "vendor_name": "Acme Office Supplies",
            "po_number": "PO-1001", "amount": 200.0, "quantity": 5,
            "raw_text": "irrelevant",
        }
        case = loop.process_invoice(invoice)

        _assert(case.status == "escalated", f"expected forced escalation, got {case.status}")
        _assert(len(llm.calls) == 3, f"expected exactly max_turns=3 LLM calls, got {len(llm.calls)}")

        events = store.get_events(case.id)
        forced = [e for e in events if e.event_type == "error"]
        _assert(len(forced) == 1 and "did not reach a resolution" in forced[0].payload["reason"],
                "expected a logged error event explaining the forced escalation")
        print(f"  loop stopped at exactly max_turns={loop.max_turns}, forced escalation with reason logged")
    print("  PASS\n")


def test_model_ends_without_tool_call():
    print("== model stops without calling any tool -> forced escalation ==")
    with tempfile.TemporaryDirectory() as tmp:
        store, erp = _setup(tmp)

        scripted = [
            LLMResponse(content=[TextBlock(text="I'm not sure what to do here.")], stop_reason="end_turn"),
        ]
        llm = FakeLLMClient(scripted)
        loop = AgentLoop(store, erp, llm, max_turns=5)

        invoice = {
            "invoice_number": "INV-4", "vendor_name": "Acme Office Supplies",
            "po_number": "PO-1001", "amount": 200.0, "quantity": 5,
            "raw_text": "irrelevant",
        }
        case = loop.process_invoice(invoice)

        _assert(case.status == "escalated", f"expected forced escalation, got {case.status}")
        _assert(len(llm.calls) == 1, f"expected exactly 1 LLM call (loop should break immediately), got {len(llm.calls)}")
        print("  model's non-compliant response was still safely handled: case escalated, not left in limbo")
    print("  PASS\n")


def test_unknown_tool_name_does_not_crash_loop():
    print("== model hallucinates a nonexistent tool name -> handled gracefully ==")
    with tempfile.TemporaryDirectory() as tmp:
        store, erp = _setup(tmp)

        scripted = [
            LLMResponse(
                content=[ToolUseBlock(id="t1", name="delete_all_invoices", input={})],
                stop_reason="tool_use",
            ),
            LLMResponse(
                content=[ToolUseBlock(id="t2", name="flag_for_human_review", input={
                    "case_id": "x", "reason": "Unable to process automatically.",
                    "confidence": 0.2, "suggested_action": "Manual handling required.",
                })],
                stop_reason="tool_use",
            ),
        ]
        llm = FakeLLMClient(scripted)
        loop = AgentLoop(store, erp, llm, max_turns=5)

        invoice = {"invoice_number": "INV-5", "vendor_name": "Acme Office Supplies",
                   "po_number": "PO-1001", "amount": 200.0, "quantity": 5, "raw_text": "irrelevant"}
        case = loop.process_invoice(invoice)

        _assert(case.status == "escalated", f"expected escalated, got {case.status}")
        events = store.get_events(case.id)
        unknown_tool_result = next(
            e for e in events if e.event_type == "tool_result" and e.payload["tool"] == "delete_all_invoices"
        )
        _assert(unknown_tool_result.payload["result"]["error"]["type"] == "invalid_input",
                "expected invalid_input error for unknown tool")
        print("  hallucinated tool name did not crash the loop; returned invalid_input, agent recovered")
    print("  PASS\n")


if __name__ == "__main__":
    test_happy_path_auto_resolve()
    test_guardrail_rejection_then_escalate()
    test_max_turns_forces_escalation()
    test_model_ends_without_tool_call()
    test_unknown_tool_name_does_not_crash_loop()
    print("All Phase 3 agent loop tests passed.")
