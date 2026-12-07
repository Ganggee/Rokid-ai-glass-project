"""Gemini provider (Google Gen AI SDK, ``google-genai``; Gemini Developer API, generateContent).

* Model id comes from settings (LLM_MODEL / *_MODEL); nothing is hard-coded here.
* Function calling: tools -> FunctionDeclaration(parameters_json_schema=...), automatic function calling is OFF
  (the orchestrator validates and runs tools itself). The model's own Content (with thought signatures) is kept as
  ``provider_state`` and sent back unchanged in the next round of the same turn.
* Errors are mapped to LLMError kinds; the API key is never put in a message or a log line.
Live behaviour is verified only when GEMINI_API_KEY is set (scripts/agent_live_check.py); see the report.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from .base import Capabilities, ImagePart, LLMError, LLMResponse, Message, ToolCall, ToolSpec, Usage

_MODE = {"auto": "AUTO", "any": "ANY", "none": "NONE"}


def _sdk():
    try:
        from google import genai
        from google.genai import errors as gerrors
        from google.genai import types
    except ImportError as exc:  # pragma: no cover - depends on the server install
        raise LLMError("not_configured", "google-genai is not installed (pip install -r backend/requirements.txt)") from exc
    return genai, types, gerrors


def map_api_error(code: int | None, text: str) -> LLMError:
    t = (text or "").lower()
    if code in (401, 403) or "api key not valid" in t or "permission" in t and code == 403:
        return LLMError("auth_failed", "Gemini rejected the API key (401/403)", status=code)
    if code == 429:
        return LLMError("rate_limited", "Gemini rate limit or quota exceeded (429)", retryable=True, status=code)
    if code == 404 or ("model" in t and ("not found" in t or "not supported" in t)):
        return LLMError("model_unavailable", "Model not found or not supported (check LLM_MODEL)", status=code)
    if code == 400:
        return LLMError("bad_request", "Gemini rejected the request (400)", status=code)
    if code is not None and code >= 500:
        return LLMError("provider_error", f"Gemini server error ({code})", retryable=True, status=code)
    return LLMError("provider_error", f"Gemini error ({code})", status=code)


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str, timeout_seconds: float = 30.0, temperature: float | None = None,
                 client: Any = None):
        if not api_key:
            raise LLMError("not_configured", "GEMINI_API_KEY is not set on the server")
        if not model:
            raise LLMError("not_configured", "LLM_MODEL is not set (choose a current Gemini Flash model id)")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature
        self.capabilities = Capabilities(tool_calling=True, structured_output=True, image_input=True, live=True)
        genai, self._types, self._errors = _sdk()
        if client is None:
            opts = self._types.HttpOptions(
                timeout=int(timeout_seconds * 1000),
                retry_options=self._types.HttpRetryOptions(attempts=2, http_status_codes=[429, 500, 502, 503, 504]))
            client = genai.Client(api_key=api_key, http_options=opts)
        self._client = client

    # ------------------------------------------------------------------ conversion
    def _contents(self, messages: list[Message]) -> list[Any]:
        T = self._types
        out = []
        for m in messages:
            if m.role == "assistant" and m.provider_state is not None:
                out.append(m.provider_state)  # exact model Content (thought signatures included)
                continue
            if m.role == "tool":
                parts = [T.Part.from_function_response(name=r.name, response=r.content, id=r.call_id or None)
                         for r in m.tool_results]
                out.append(T.Content(role="user", parts=parts))
                continue
            parts = []
            if m.text:
                parts.append(T.Part.from_text(text=m.text))
            for img in m.images:
                parts.append(T.Part.from_bytes(data=img.data, mime_type=img.mime_type))
            if not parts:
                continue
            out.append(T.Content(role="model" if m.role == "assistant" else "user", parts=parts))
        return out

    def _config(self, system: str, tools: list[ToolSpec], tool_mode: str, **extra):
        T = self._types
        kw: dict[str, Any] = {"system_instruction": system or None,
                              "automatic_function_calling": T.AutomaticFunctionCallingConfig(disable=True)}
        if self.temperature is not None:
            kw["temperature"] = self.temperature
        if tools:
            kw["tools"] = [T.Tool(function_declarations=[
                T.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
                for t in tools])]
            kw["tool_config"] = T.ToolConfig(function_calling_config=T.FunctionCallingConfig(mode=_MODE.get(tool_mode, "AUTO")))
        kw.update(extra)
        return T.GenerateContentConfig(**kw)

    def _call(self, contents, config):
        t0 = time.monotonic()
        try:
            resp = self._client.models.generate_content(model=self.model, contents=contents, config=config)
        except self._errors.APIError as exc:
            raise map_api_error(getattr(exc, "code", None), str(getattr(exc, "message", "") or exc)) from None
        except LLMError:
            raise
        except Exception as exc:  # httpx/httpx2 timeouts and connection errors (class names differ by transport)
            name = type(exc).__name__.lower()
            if "timeout" in name or "timed out" in str(exc).lower():
                raise LLMError("timeout", f"Gemini did not answer within {self.timeout_seconds:.0f} s", retryable=True) from None
            if "connect" in name or "network" in name or isinstance(exc, OSError):
                raise LLMError("network", "Cannot reach the Gemini API (network)", retryable=True) from None
            raise LLMError("provider_error", f"Gemini call failed ({type(exc).__name__})") from None
        return resp, int((time.monotonic() - t0) * 1000)

    @staticmethod
    def _usage(resp) -> Usage:
        u = getattr(resp, "usage_metadata", None)
        if u is None:
            return Usage()
        return Usage(input_tokens=int(u.prompt_token_count or 0), output_tokens=int(u.candidates_token_count or 0),
                     thinking_tokens=int(u.thoughts_token_count or 0))

    def _first(self, resp):
        cands = getattr(resp, "candidates", None) or []
        if not cands:
            fb = getattr(resp, "prompt_feedback", None)
            if fb is not None and getattr(fb, "block_reason", None):
                raise LLMError("blocked", f"Gemini blocked the prompt ({fb.block_reason})")
            raise LLMError("bad_response", "Gemini returned no candidate")
        return cands[0]

    # ------------------------------------------------------------------ interface
    def chat(self, system: str, messages: list[Message], tools: list[ToolSpec], *, tool_mode: str = "auto") -> LLMResponse:
        resp, ms = self._call(self._contents(messages), self._config(system, tools, tool_mode))
        cand = self._first(resp)
        finish = str(getattr(cand, "finish_reason", None) or "") or None
        content = cand.content
        calls, texts = [], []
        for p in (getattr(content, "parts", None) or []):
            if getattr(p, "function_call", None) is not None:
                fc = p.function_call
                args = fc.args if isinstance(fc.args, dict) else {}
                calls.append(ToolCall(id=fc.id or uuid.uuid4().hex[:12], name=fc.name or "", args=dict(args)))
            elif getattr(p, "text", None) and not getattr(p, "thought", False):
                texts.append(p.text)
        if not calls and not texts:
            if finish and "MALFORMED" in finish.upper():
                raise LLMError("bad_response", "Gemini produced a malformed function call")
            if finish and ("SAFETY" in finish.upper() or "BLOCK" in finish.upper() or "PROHIBITED" in finish.upper()):
                raise LLMError("blocked", f"Gemini stopped the answer ({finish})")
        return LLMResponse(text="".join(texts).strip(), tool_calls=calls, usage=self._usage(resp), latency_ms=ms,
                           model=self.model, finish_reason=finish, provider_state=content)

    def generate_json(self, system: str, user: str, schema: dict[str, Any], *,
                      images: list[ImagePart] | None = None) -> tuple[Any, LLMResponse]:
        msg = Message(role="user", text=user, images=list(images or []))
        cfg = self._config(system, [], "none", response_mime_type="application/json", response_json_schema=schema)
        resp, ms = self._call(self._contents([msg]), cfg)
        cand = self._first(resp)
        text = "".join(p.text for p in (getattr(cand.content, "parts", None) or [])
                       if getattr(p, "text", None) and not getattr(p, "thought", False)).strip()
        out = LLMResponse(text=text, tool_calls=[], usage=self._usage(resp), latency_ms=ms, model=self.model,
                          finish_reason=str(getattr(cand, "finish_reason", None) or "") or None)
        try:
            return json.loads(text), out
        except ValueError:
            raise LLMError("bad_response", "Gemini JSON reply could not be parsed") from None

    def generate_text(self, system: str, user: str, *, images: list[ImagePart] | None = None,
                      json_mode: bool = True) -> LLMResponse:
        """Single call without tools for the existing feature prompts (they parse/validate the text themselves)."""
        extra = {"response_mime_type": "application/json"} if json_mode else {}
        resp, ms = self._call(self._contents([Message(role="user", text=user, images=list(images or []))]),
                              self._config(system, [], "none", **extra))
        cand = self._first(resp)
        text = "".join(p.text for p in (getattr(cand.content, "parts", None) or [])
                       if getattr(p, "text", None) and not getattr(p, "thought", False)).strip()
        return LLMResponse(text=text, tool_calls=[], usage=self._usage(resp), latency_ms=ms, model=self.model,
                           finish_reason=str(getattr(cand, "finish_reason", None) or "") or None)
