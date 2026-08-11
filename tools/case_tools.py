"""
Case-mutating tools.

Unlike tools/erp_tools.py, everything here changes state, so every
tool follows the same pattern:
  1. Validate input
  2. Check injected failures (test hook)
  3. Claim an idempotency key BEFORE doing anything irreversible
  4. Perform the action
  5. Log a case_event describing what happened and why

Step 3 is what prevents a retried/crashed/re-run agent loop from
resolving the same case twice or sending the same vendor email twice.
"""

from __future__ import annotations

from typing import Optional

from db.case_store import CaseStore, IdempotencyError
from tools.envelope import ToolResult, ok, err
from tools.failures import FailureInjector
from tools.guardrails import check_auto_resolve_allowed


def _check_injected_failure(injector: FailureInjector, tool_name: str) -> Optional[ToolResult]:
    failure = injector.should_fail(tool_name)
    if failure == "timeout":
        return err("timeout", f"{tool_name}: operation timed out", retryable=True)
    if failure == "rate_limited":
        return err("rate_limited", f"{tool_name}: rate limit exceeded", retryable=True)
    if failure == "internal_error":
        return err("internal_error", f"{tool_name}: unexpected failure", retryable=False)
    return None


def flag_for_human_review(
    injector: FailureInjector,
    store: CaseStore,
    case_id: str,
    reason: str,
    confidence: float,
    suggested_action: str,
) -> ToolResult:
    """Escalates a case. Not guarded by an idempotency key - re-escalating
    a case that's already escalated (e.g. the agent re-evaluates it and
    reaches the same conclusion) is harmless and shouldn't hard-fail, but
    we do avoid duplicate log noise by checking current status first."""
    if not (0.0 <= confidence <= 1.0):
        return err("invalid_input", "confidence must be between 0.0 and 1.0")
    if not reason:
        return err("invalid_input", "reason is required")

    injected = _check_injected_failure(injector, "flag_for_human_review")
    if injected:
        return injected

    try:
        case = store.get_case(case_id)
    except KeyError:
        return err("not_found", f"No such case: {case_id}")

    if case.status == "escalated":
        return ok({"case_id": case_id, "status": "escalated", "note": "already escalated, no-op"})

    store.update_case(case_id, status="escalated", confidence=confidence)
    store.log_event(case_id, "escalation", {
        "reason": reason,
        "confidence": confidence,
        "suggested_action": suggested_action,
    })

    return ok({"case_id": case_id, "status": "escalated"})


def resolve_case(
    injector: FailureInjector,
    store: CaseStore,
    case_id: str,
    exception_type: str,
    dollar_amount: float,
    confidence: float,
    resolution: str,
    rationale: str,
) -> ToolResult:
    """Auto-resolves a case. This is the highest-stakes tool in the
    system, so it's the most heavily guarded:
      - guardrails.check_auto_resolve_allowed() is a hard, code-level
        gate the model cannot talk its way past
      - an idempotency key is claimed before the case is marked
        resolved, so a retried call can never resolve the same case twice
    """
    if not resolution or not rationale:
        return err("invalid_input", "resolution and rationale are required")

    injected = _check_injected_failure(injector, "resolve_case")
    if injected:
        return injected

    try:
        case = store.get_case(case_id)
    except KeyError:
        return err("not_found", f"No such case: {case_id}")

    if case.status in ("resolved_auto", "resolved_human", "closed"):
        return err("idempotency_conflict", f"Case {case_id} is already {case.status}")

    decision = check_auto_resolve_allowed(exception_type, dollar_amount, confidence)
    if not decision.allowed:
        # Guardrail blocked it - this is not a tool failure, it's the
        # guardrail doing its job. Log it and tell the agent to escalate.
        store.log_event(case_id, "agent_decision", {
            "attempted": "resolve_case",
            "blocked_by_guardrail": True,
            "reason": decision.reason,
        })
        return err("invalid_input", f"Guardrail blocked auto-resolution: {decision.reason}")

    idem_key = f"resolve-{case_id}"
    try:
        store.claim_idempotency_key(idem_key, case_id, "resolve_case")
    except IdempotencyError:
        return err("idempotency_conflict", f"Case {case_id} has already been resolved")

    store.update_case(
        case_id,
        status="resolved_auto",
        exception_type=exception_type,
        confidence=confidence,
        resolution=resolution,
    )
    store.log_event(case_id, "agent_decision", {
        "attempted": "resolve_case",
        "blocked_by_guardrail": False,
        "resolution": resolution,
        "rationale": rationale,
    })

    return ok({"case_id": case_id, "status": "resolved_auto", "resolution": resolution})


def send_vendor_query(
    injector: FailureInjector,
    store: CaseStore,
    case_id: str,
    message: str,
) -> ToolResult:
    """Drafts a clarification request to the vendor. In v1 this never
    actually sends anything (see Section 4 of the project plan, 'out of
    scope') - it logs a 'would send' event. Still goes through the
    idempotency gate so the eventual real-send version is safe by
    construction rather than needing a rewrite."""
    if not message:
        return err("invalid_input", "message is required")

    injected = _check_injected_failure(injector, "send_vendor_query")
    if injected:
        return injected

    try:
        store.get_case(case_id)
    except KeyError:
        return err("not_found", f"No such case: {case_id}")

    idem_key = f"vendor-query-{case_id}"
    try:
        store.claim_idempotency_key(idem_key, case_id, "send_vendor_query")
    except IdempotencyError:
        return err("idempotency_conflict", f"A vendor query was already sent for case {case_id}")

    store.log_event(case_id, "tool_call", {
        "tool": "send_vendor_query",
        "message": message,
        "note": "SIMULATED - no real email sent (out of scope for v1)",
    })

    return ok({"case_id": case_id, "sent": False, "simulated": True})
