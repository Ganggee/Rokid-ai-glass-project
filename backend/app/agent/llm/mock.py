"""Mock provider for tests and offline demos. It is NEVER a real model: Capabilities.live is False and every
agent response made with it carries llm.live=false / is_demo=true, so a mock reply cannot pass for a real one.

Script: a list of steps, consumed one per chat() call. A step is
  {"text": "..."}                                  plain answer
  {"calls": [{"name": "inventory_get_stock", "args": {...}}]}   tool calls (provider-safe names)
  {"error": "timeout"}                             raise LLMError(kind)
  {"json": {...}}                                  reply for generate_json
or a callable(messages, tools) -> step. LLM_PROVIDER=mock with no script answers that no script is set.
"""
from __future__ import annotations

import itertools
from typing import Any, Callable

from .base import Capabilities, ImagePart, LLMError, LLMResponse, Message, ToolCall, ToolSpec, Usage

_ids = itertools.count(1)


class MockProvider:
    name = "mock"

    def __init__(self, script: list[Any] | Callable | None = None, model: str = "mock-model"):
        self.model = model
        self.capabilities = Capabilities(tool_calling=True, structured_output=True, image_input=True, live=False)
        self.script = script
        self.calls: list[dict[str, Any]] = []  # what the agent sent (tests assert on it)

    @classmethod
    def from_file(cls, path: str) -> "MockProvider":
        """UI harness / offline demo: {"rules": [{"contains": "QR", "step": {...}}, ...], "default": {...}}.
        The step is chosen by the LAST user text (tool-result rounds reuse "after_tool"). Marked live=False."""
        import json
        from pathlib import Path as _P

        spec = json.loads(_P(path).read_text(encoding="utf-8"))

        def pick(messages, tools):
            if messages and messages[-1].role == "tool":
                return spec.get("after_tool") or {"text": "(mock) 도구 결과를 받았습니다."}
            text = next((m.text for m in reversed(messages) if m.role == "user"), "") if messages else ""
            for rule in spec.get("rules", []):
                if rule["contains"] in text:
                    return rule["step"]
            return spec.get("default") or {"text": "(mock) 스크립트에 없는 발화입니다."}

        return cls(pick, model="mock-file")

    def _next(self, messages, tools) -> Any:
        if callable(self.script):
            return self.script(messages, tools)
        if not self.script:
            raise LLMError("not_configured", "Mock provider has no scripted reply (tests only)")
        return self.script.pop(0)

    def chat(self, system: str, messages: list[Message], tools: list[ToolSpec], *, tool_mode: str = "auto") -> LLMResponse:
        self.calls.append({"system": system, "messages": list(messages), "tools": [t.name for t in tools]})
        step = self._next(messages, tools) or {}
        if "error" in step:
            raise LLMError(step["error"], f"mock {step['error']}", retryable=step["error"] in ("timeout", "rate_limited"))
        calls = [ToolCall(id=f"call{next(_ids)}", name=c["name"], args=dict(c.get("args") or {}))
                 for c in step.get("calls", [])]
        return LLMResponse(text=step.get("text", ""), tool_calls=calls, usage=Usage(10, 5), latency_ms=1,
                           model=self.model, finish_reason="STOP")

    def generate_json(self, system: str, user: str, schema: dict[str, Any], *,
                      images: list[ImagePart] | None = None) -> tuple[Any, LLMResponse]:
        self.calls.append({"system": system, "user": user, "schema": schema, "images": len(images or [])})
        step = self._next([], []) or {}
        if "error" in step:
            raise LLMError(step["error"], f"mock {step['error']}")
        return step.get("json"), LLMResponse(text="", tool_calls=[], usage=Usage(10, 5), latency_ms=1, model=self.model)

    def generate_text(self, system: str, user: str, *, images: list[ImagePart] | None = None,
                      json_mode: bool = True) -> LLMResponse:
        self.calls.append({"system": system, "user": user, "images": len(images or [])})
        step = self._next([], []) or {}
        if "error" in step:
            raise LLMError(step["error"], f"mock {step['error']}")
        return LLMResponse(text=step.get("text", ""), tool_calls=[], usage=Usage(10, 5), latency_ms=1, model=self.model)
