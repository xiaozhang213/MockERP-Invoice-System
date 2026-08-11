"""
LLM client abstraction.

The agent loop (agent/loop.py) depends on this interface, not on the
`anthropic` package directly. This is a deliberate choice, not just
tidiness:

  - AnthropicLLMClient wraps the real SDK for production use.
  - FakeLLMClient returns scripted responses for tests, so the loop's
    control logic (state machine transitions, tool dispatch, guardrail
    error relay, max-turns handling) can be fully unit tested without
    a network connection or API key - which matters a lot in sandboxed
    dev/CI environments, and is why this project's tests run green
    with zero external dependencies.

Both return the same shape (LLMResponse: content blocks + stop_reason),
mirroring the actual Anthropic SDK response object closely enough that
swapping one for the other requires no changes to loop.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class TextBlock:
    text: str
    type: str = "text"


@dataclass
class ToolUseBlock:
    id: str
    name: str
    input: dict
    type: str = "tool_use"


@dataclass
class LLMResponse:
    content: list  # list of TextBlock | ToolUseBlock (or real SDK blocks)
    stop_reason: str


class LLMClient(Protocol):
    def create_message(self, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        ...


class AnthropicLLMClient:
    """Thin wrapper around the real Anthropic API. Import of the `anthropic`
    package is deferred to __init__ so that importing this module - and
    therefore agent/loop.py - never requires the package to be installed
    unless you actually instantiate this class."""

    def __init__(self, model: str = "claude-sonnet-4-6", max_tokens: int = 1500):
        import anthropic  # deferred import - see class docstring
        self._client = anthropic.Anthropic()
        self.model = model
        self.max_tokens = max_tokens

    def create_message(self, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        response = self._client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
            tools=tools,
        )
        return LLMResponse(content=response.content, stop_reason=response.stop_reason)


class FakeLLMClient:
    """Returns a pre-scripted sequence of LLMResponse objects, one per
    call, in order. Used to deterministically test multi-turn agent
    behavior (tool call -> tool result -> next tool call -> ...) without
    hitting a real model. Records every call it received so tests can
    assert on what the loop actually sent."""

    def __init__(self, scripted_responses: list[LLMResponse]):
        self._responses = list(scripted_responses)
        self.calls: list[dict[str, Any]] = []

    def create_message(self, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        self.calls.append({"system": system, "messages": messages, "tools": tools})
        if not self._responses:
            raise RuntimeError(
                "FakeLLMClient ran out of scripted responses - the loop made "
                "more calls than the test scripted for. Either the loop has "
                "a bug (not stopping when it should) or the script needs "
                "another response."
            )
        return self._responses.pop(0)
