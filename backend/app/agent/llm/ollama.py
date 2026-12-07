"""Ollama provider (local LLM) - interface-compatible placeholder for a later phase. NOT VERIFIED: no Ollama server
or model was run in this PoC. Uses the documented /api/chat endpoint with ``tools`` and ``format`` (JSON schema).
Whether a given local model supports tool calling or images is model-specific: set the capability flags from
OLLAMA_* settings after testing; the orchestrator refuses tool use when tool_calling is False.
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from .base import Capabilities, ImagePart, LLMError, LLMResponse, Message, ToolCall, ToolSpec, Usage


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str, model: str, timeout_seconds: float = 60.0, *, tool_calling: bool = True,
                 image_input: bool = False):
        if not model:
            raise LLMError("not_configured", "OLLAMA_MODEL is not set")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.capabilities = Capabilities(tool_calling=tool_calling, structured_output=True, image_input=image_input,
                                         live=True)

    def _post(self, body: dict) -> tuple[dict, int]:
        req = urllib.request.Request(self.base_url + "/api/chat", data=json.dumps(body).encode(), method="POST",
                                     headers={"content-type": "application/json"})
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:  # noqa: S310 - configured local URL
                return json.loads(resp.read().decode("utf-8")), int((time.monotonic() - t0) * 1000)
        except urllib.error.HTTPError as exc:
            raise LLMError("model_unavailable" if exc.code == 404 else "provider_error", f"Ollama HTTP {exc.code}") from None
        except (TimeoutError, socket.timeout):
            raise LLMError("timeout", "Ollama timed out", retryable=True) from None
        except (urllib.error.URLError, OSError):
            raise LLMError("network", "Cannot reach Ollama (OLLAMA_BASE_URL)", retryable=True) from None
        except ValueError:
            raise LLMError("bad_response", "Ollama reply is not JSON") from None

    def _messages(self, system: str, messages: list[Message]) -> list[dict]:
        import base64

        out = [{"role": "system", "content": system}] if system else []
        for m in messages:
            if m.role == "tool":
                out += [{"role": "tool", "tool_name": r.name, "content": json.dumps(r.content, ensure_ascii=False)}
                        for r in m.tool_results]
                continue
            d: dict[str, Any] = {"role": m.role, "content": m.text}
            if m.images:
                d["images"] = [base64.b64encode(i.data).decode() for i in m.images]
            if m.tool_calls:
                d["tool_calls"] = [{"function": {"name": c.name, "arguments": c.args}} for c in m.tool_calls]
            out.append(d)
        return out

    def chat(self, system: str, messages: list[Message], tools: list[ToolSpec], *, tool_mode: str = "auto") -> LLMResponse:
        body: dict[str, Any] = {"model": self.model, "stream": False, "messages": self._messages(system, messages)}
        if tools and tool_mode != "none":
            if not self.capabilities.tool_calling:
                raise LLMError("unsupported", "This Ollama model is configured without tool calling")
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                               "parameters": t.parameters}} for t in tools]
        data, ms = self._post(body)
        msg = data.get("message") or {}
        calls = [ToolCall(id=uuid.uuid4().hex[:12], name=(c.get("function") or {}).get("name", ""),
                          args=(c.get("function") or {}).get("arguments") or {}) for c in msg.get("tool_calls") or []]
        return LLMResponse(text=str(msg.get("content") or "").strip(), tool_calls=calls,
                           usage=Usage(int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0)),
                           latency_ms=ms, model=self.model, finish_reason=data.get("done_reason"))

    def generate_json(self, system: str, user: str, schema: dict[str, Any], *,
                      images: list[ImagePart] | None = None) -> tuple[Any, LLMResponse]:
        if images and not self.capabilities.image_input:
            raise LLMError("unsupported", "This Ollama model is configured without image input")
        body = {"model": self.model, "stream": False, "format": schema,
                "messages": self._messages(system, [Message(role="user", text=user, images=list(images or []))])}
        data, ms = self._post(body)
        text = str((data.get("message") or {}).get("content") or "")
        out = LLMResponse(text=text, tool_calls=[], usage=Usage(int(data.get("prompt_eval_count") or 0),
                                                                int(data.get("eval_count") or 0)), latency_ms=ms, model=self.model)
        try:
            return json.loads(text), out
        except ValueError:
            raise LLMError("bad_response", "Ollama JSON reply could not be parsed") from None
