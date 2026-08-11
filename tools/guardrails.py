"""
Guardrails: the hard limits on what the agent may do autonomously.

This module is deliberately separate from the agent's own reasoning.
The distinction matters:

  - SOFT logic lives in the agent's prompt/reasoning: "is a 2% price
    variance close enough to approve?" The model can be wrong here,
    and that's an acceptable, recoverable risk.
  - HARD guardrails live here, in plain Python, and are checked before
    any side-effecting tool executes. The model cannot reason its way
    around them, because they're not part of its reasoning - they're
    a precondition check the code enforces regardless of what the
    model decided or how confident it claims to be.

If you're demoing this project, this file is the one to point at when
someone asks "how do you stop the agent from doing something dumb."
"""

from __future__ import annotations

from dataclasses import dataclass

# ---------------------------------------------------------------------
# Tunable thresholds
# ---------------------------------------------------------------------

# Never auto-resolve a case involving more money than this, regardless
# of confidence or exception type.
AUTO_RESOLVE_DOLLAR_CEILING = 500.00

# Below this confidence, auto-resolution is blocked outright.
MIN_CONFIDENCE_FOR_AUTO_RESOLVE = 0.80

# Exception types that must always go to a human, no matter how small
# the dollar amount or how confident the model is. Vendor mismatches
# and duplicates carry fraud/overpayment risk that a dollar ceiling
# alone doesn't capture.
NEVER_AUTO_RESOLVE_TYPES = frozenset({"vendor_mismatch", "duplicate", "malformed_data"})


@dataclass
class GuardrailDecision:
    allowed: bool
    reason: str


def check_auto_resolve_allowed(
    exception_type: str,
    dollar_amount: float,
    confidence: float,
) -> GuardrailDecision:
    """The single choke point every auto-resolution must pass through.
    Called from tools/case_tools.py:resolve_case - not from the agent
    loop - so there is no code path that can auto-resolve a case
    without going through this check."""

    if exception_type in NEVER_AUTO_RESOLVE_TYPES:
        return GuardrailDecision(
            allowed=False,
            reason=(
                f"Exception type '{exception_type}' is never eligible for "
                f"auto-resolution regardless of confidence or amount."
            ),
        )

    if dollar_amount > AUTO_RESOLVE_DOLLAR_CEILING:
        return GuardrailDecision(
            allowed=False,
            reason=(
                f"Amount ${dollar_amount:,.2f} exceeds the auto-resolve "
                f"ceiling of ${AUTO_RESOLVE_DOLLAR_CEILING:,.2f}."
            ),
        )

    if confidence < MIN_CONFIDENCE_FOR_AUTO_RESOLVE:
        return GuardrailDecision(
            allowed=False,
            reason=(
                f"Confidence {confidence:.2f} is below the required "
                f"minimum of {MIN_CONFIDENCE_FOR_AUTO_RESOLVE:.2f}."
            ),
        )

    return GuardrailDecision(allowed=True, reason="Within auto-resolve limits.")
