"""
The agent loop.

Ties together the case store, mock ERP, tools, and an LLM client into
a single process_invoice() call that takes a raw invoice in and
returns a Case in a terminal state (resolved_auto or escalated).

A few design decisions worth calling out:

1. **case_id is never trusted from the model.** Every tool schema asks
   the model to pass case_id, because that's necessary for a real
   multi-turn tool-use conversation to make sense to the model. But
   the loop overwrites whatever case_id the model sends for
   side-effecting tools with the actual case_id it knows server-side,
   before the tool ever executes. This closes off an entire class of
   bug/attack where a hallucinated or copy-pasted case_id from
   somewhere else in context could cause the agent to resolve or
   escalate the wrong case.

2. **The loop enforces its own state machine transitions**
   (new -> matching -> classifying), not the model. The model doesn't
   get a tool to set case status directly - status only ever changes
   as a side effect of a real action (a tool call happening, or
   resolve_case/flag_for_human_review succeeding). This keeps "what
   state is this case in" as a fact the code can verify, not a claim
   the model makes about itself.

3. **max_turns is a hard safety net.** If the model burns through its
   turn budget without resolving or escalating, the loop force-
   escalates on its behalf, with the reason logged. A case can never
   silently fall out of the pipeline.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from db.case_store import Case, CaseStore
from mock_erp.erp import MockERP
from tools import erp_tools, case_tools
from tools.envelope import ToolResult, err
from tools.failures import FailureInjector
from tools.schemas import TOOL_SCHEMAS
from agent.llm_client import LLMClient, ToolUseBlock
from agent.prompts import SYSTEM_PROMPT, build_initial_user_message

TERMINAL_STATUSES = {"resolved_auto", "escalated", "resolved_human", "closed"}

# Tools whose case_id argument is always overwritten with the real,
# server-known case_id before execution - see module docstring point 1.
CASE_SCOPED_TOOLS = {"flag_for_human_review", "resolve_case", "send_vendor_query"}


class AgentLoop:
    def __init__(
        self,
        store: CaseStore,
        erp: MockERP,
        llm_client: LLMClient,
        injector: Optional[FailureInjector] = None,
        max_turns: int = 8,
    ):
        self.store = store
        self.erp = erp
        self.llm_client = llm_client
        self.injector = injector or FailureInjector()
        self.max_turns = max_turns

    # -----------------------------------------------------------------
    # Public entry point
    # -----------------------------------------------------------------

    def process_invoice(self, invoice: dict) -> Case:
        case = self.store.create_case(
            invoice_id=invoice.get("invoice_number", "UNKNOWN"),
            vendor_name=invoice.get("vendor_name"),
            po_number=invoice.get("po_number"),
            invoice_amount=invoice.get("amount"),
        )
        self.store.update_case(case.id, status="matching")

        dispatch = self._build_dispatch_table(case.id)
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": build_initial_user_message(invoice, case.id)}
        ]

        turns_used = 0
        for turn in range(self.max_turns):
            turns_used = turn + 1
            response = self.llm_client.create_message(
                system=SYSTEM_PROMPT, messages=messages, tools=TOOL_SCHEMAS
            )
            messages.append({"role": "assistant", "content": response.content})

            tool_use_blocks = [b for b in response.content if getattr(b, "type", None) == "tool_use"]

            if not tool_use_blocks:
                # Model stopped without calling a tool at all. Per the
                # system prompt this shouldn't happen, but the loop
                # doesn't trust the model to always follow instructions -
                # it verifies via case status below and force-escalates
                # if the case is still non-terminal.
                break

            tool_result_blocks = []
            for block in tool_use_blocks:
                result = self._execute_tool(case.id, dispatch, block)
                tool_result_blocks.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(result.to_dict()),
                })
            messages.append({"role": "user", "content": tool_result_blocks})

            case = self.store.get_case(case.id)

            # First real tool activity moves the case from "matching"
            # into "classifying" - a code-driven transition, not one the
            # model requests.
            if case.status == "matching":
                case = self.store.update_case(case.id, status="classifying")

            if case.status in TERMINAL_STATUSES:
                return case

        # Loop exhausted (either max_turns reached, or the model stopped
        # without using a tool) without reaching a terminal state.
        case = self.store.get_case(case.id)
        if case.status not in TERMINAL_STATUSES:
            reason = (
                f"Agent did not reach a resolution within {self.max_turns} turns."
                if turns_used >= self.max_turns
                else "Agent ended its turn without resolving or escalating the case."
            )
            self.store.log_event(case.id, "error", {"reason": reason, "turns_used": turns_used})
            case_tools.flag_for_human_review(
                self.injector, self.store, case.id,
                reason=reason, confidence=0.0,
                suggested_action="Manual review required - agent did not complete automated triage.",
            )
            case = self.store.get_case(case.id)

        return case

    # -----------------------------------------------------------------
    # Internals
    # -----------------------------------------------------------------

    def _build_dispatch_table(self, case_id: str) -> dict:
        """Binds each tool schema name to a callable. Read-only ERP tools
        get injector+erp bound; side-effecting case tools additionally
        get case_id bound here (fixed for this invoice's whole run) so
        it can never drift from what the model sends - see module
        docstring point 1."""
        return {
            "get_purchase_order": lambda **kw: erp_tools.get_purchase_order(
                self.injector, self.erp, **kw
            ),
            "search_purchase_orders": lambda **kw: erp_tools.search_purchase_orders(
                self.injector, self.erp, **kw
            ),
            "get_invoice_history": lambda **kw: erp_tools.get_invoice_history(
                self.injector, self.erp, **kw
            ),
            "flag_for_human_review": lambda **kw: case_tools.flag_for_human_review(
                self.injector, self.store, case_id=case_id,
                **{k: v for k, v in kw.items() if k != "case_id"},
            ),
            "resolve_case": lambda **kw: case_tools.resolve_case(
                self.injector, self.store, case_id=case_id,
                **{k: v for k, v in kw.items() if k != "case_id"},
            ),
            "send_vendor_query": lambda **kw: case_tools.send_vendor_query(
                self.injector, self.store, case_id=case_id,
                **{k: v for k, v in kw.items() if k != "case_id"},
            ),
        }

    def _execute_tool(self, case_id: str, dispatch: dict, block: ToolUseBlock) -> ToolResult:
        model_supplied_case_id = block.input.get("case_id")
        log_payload = {"tool": block.name, "input": block.input}
        if block.name in CASE_SCOPED_TOOLS and model_supplied_case_id not in (None, case_id):
            log_payload["case_id_overridden"] = {
                "model_supplied": model_supplied_case_id, "actual": case_id,
            }
        self.store.log_event(case_id, "tool_call", log_payload)

        fn = dispatch.get(block.name)
        if fn is None:
            result = err("invalid_input", f"Unknown tool: {block.name}")
        else:
            try:
                result = fn(**block.input)
            except Exception as e:  # noqa: BLE001 - deliberately broad: tool bugs must not crash the loop
                result = err("internal_error", f"Unhandled exception in tool '{block.name}': {e}")

        self.store.log_event(case_id, "tool_result", {"tool": block.name, "result": result.to_dict()})
        return result
