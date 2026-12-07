"""Provider-neutral LLM interface.

The orchestrator and the tools only see these types. Gemini's Content/Part/FunctionCall objects (or Ollama's JSON)
stay inside the provider module; the one exception is ``Message.provider_state``, an opaque value a provider may
attach to its own assistant message so it can send it back unchanged in the next round of the SAME turn (Gemini 3
thought signatures must be returned exactly as received).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

# Error kinds shown to the person (agent maps them to stable error codes). Never contain keys or prompts.
ERROR_KINDS = ("not_configured", "auth_failed", "rate_limited", "timeout", "network", "model_unavailable",
               "bad_request", "bad_response", "blocked", "provider_error", "unsupported")


class LLMError(Exception):
    def __init__(self, kind: str, message: str, *, retryable: bool = False, status: int | None = None):
        super().__init__(message)
        self.kind = kind if kind in ERROR_KINDS else "provider_error"
        self.message = message
        self.retryable = retryable
        self.status = status


@dataclass
class ToolSpec:
    """What the model sees. ``name`` is the provider-safe name (letters, digits, underscore)."""
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema object


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: dict[str, Any]


@dataclass
class ImagePart:
    mime_type: str
    data: bytes


@dataclass
class Message:
    role: str  # user | assistant | tool
    text: str = ""
    images: list[ImagePart] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    provider_state: Any = None  # opaque, provider-owned (same turn only, never persisted)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.thinking_tokens += other.thinking_tokens


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    latency_ms: int
    model: str
    finish_reason: Optional[str] = None
    provider_state: Any = None


@dataclass(frozen=True)
class Capabilities:
    tool_calling: bool
    structured_output: bool
    image_input: bool
    live: bool  # True = a real external/local model; False = mock (results are never a real model's answer)


class LLMProvider(Protocol):
    name: str
    model: str
    capabilities: Capabilities

    def chat(self, system: str, messages: list[Message], tools: list[ToolSpec], *,
             tool_mode: str = "auto") -> LLMResponse:
        """One model call. tool_mode: auto | any | none. Raises LLMError."""

    def generate_json(self, system: str, user: str, schema: dict[str, Any], *,
                      images: list[ImagePart] | None = None) -> tuple[Any, LLMResponse]:
        """Schema-constrained JSON reply (parsed). Raises LLMError (bad_response on unparsable JSON)."""
