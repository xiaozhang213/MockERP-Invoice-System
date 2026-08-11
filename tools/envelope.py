"""
Standard tool result envelope.

Every tool in this project returns one of these, instead of raising
exceptions out to the agent loop or returning bare data. This matters
for a few reasons worth calling out in a README:

  1. LLM tool-use APIs work in terms of a tool_result message - the
     model needs a structured, always-parseable response whether the
     call succeeded or failed. Raising a raw Python exception would
     crash the loop instead of giving the agent something to reason
     about ("PO not found, should I search instead, or escalate?").
  2. It gives us one place to log every tool call/result pair to the
     case_events table (see tools/case_tools.py wrappers).
  3. It makes failure modes explicit and typed, instead of every
     caller having to remember which exceptions each tool might raise.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

# Error types the agent is expected to reason about differently:
#   not_found        -> the thing doesn't exist, try an alternate path (e.g. search)
#   invalid_input     -> the agent called the tool wrong, fix the call
#   timeout           -> transient, safe to retry
#   rate_limited      -> transient, retry with backoff
#   idempotency_conflict -> this side-effecting action already happened, don't repeat it
#   internal_error    -> unexpected, escalate rather than retry blindly
ERROR_TYPES = {
    "not_found", "invalid_input", "timeout", "rate_limited",
    "idempotency_conflict", "internal_error",
}


@dataclass
class ToolError:
    type: str
    message: str
    retryable: bool = False

    def __post_init__(self):
        if self.type not in ERROR_TYPES:
            raise ValueError(f"Unknown error type: {self.type}")

    def to_dict(self) -> dict:
        return {"type": self.type, "message": self.message, "retryable": self.retryable}


@dataclass
class ToolResult:
    success: bool
    data: Optional[Any] = None
    error: Optional[ToolError] = None

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "data": self.data,
            "error": self.error.to_dict() if self.error else None,
        }


def ok(data: Any = None) -> ToolResult:
    return ToolResult(success=True, data=data)


def err(error_type: str, message: str, retryable: bool = False) -> ToolResult:
    return ToolResult(success=False, error=ToolError(error_type, message, retryable))
