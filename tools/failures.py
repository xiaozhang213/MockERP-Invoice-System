"""
Failure injection.

A real ERP/email/vendor system fails in production: timeouts, rate
limits, malformed responses. If the only way tools are ever tested is
against a perfectly cooperative mock, the "handles real failure modes"
claim in the project plan is untested. This module lets tests (and,
later, a chaos-testing mode) force specific failures deterministically.

Usage:
    injector = FailureInjector()
    injector.force_next("get_purchase_order", "timeout")
    result = tools.get_purchase_order(injector, erp, "PO-123")
    # -> ToolResult(success=False, error=ToolError(type="timeout", ...))
"""

from __future__ import annotations

from collections import defaultdict
from typing import Optional


class FailureInjector:
    """Call `should_fail(tool_name)` at the top of a tool implementation.
    Returns the forced failure type once, then clears it (so tests can
    assert "fails once, succeeds on retry" behavior)."""

    def __init__(self):
        self._forced: dict[str, list[str]] = defaultdict(list)
        self._always: dict[str, str] = {}

    def force_next(self, tool_name: str, failure_type: str) -> None:
        """Force the next call to `tool_name` to fail with `failure_type`."""
        self._forced[tool_name].append(failure_type)

    def force_always(self, tool_name: str, failure_type: str) -> None:
        """Force every call to `tool_name` to fail, until cleared."""
        self._always[tool_name] = failure_type

    def clear(self, tool_name: Optional[str] = None) -> None:
        if tool_name is None:
            self._forced.clear()
            self._always.clear()
        else:
            self._forced.pop(tool_name, None)
            self._always.pop(tool_name, None)

    def should_fail(self, tool_name: str) -> Optional[str]:
        if tool_name in self._always:
            return self._always[tool_name]
        queue = self._forced.get(tool_name)
        if queue:
            return queue.pop(0)
        return None
