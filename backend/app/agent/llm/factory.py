"""Build providers from Settings. One place decides which provider/model/key a feature uses."""
from __future__ import annotations

from typing import Any

from .base import LLMError

_TEST_OVERRIDE: dict[str, Any] = {}  # tests inject a MockProvider per purpose ("agent", "vision", ...)


def set_test_provider(purpose: str, provider: Any) -> None:
    if provider is None:
        _TEST_OVERRIDE.pop(purpose, None)
    else:
        _TEST_OVERRIDE[purpose] = provider


def build_agent_provider(settings):
    """Provider for the agent (intent + tool calling). Raises LLMError('not_configured') when unusable."""
    if "agent" in _TEST_OVERRIDE:
        return _TEST_OVERRIDE["agent"]
    p = settings.llm_provider
    if p == "none":
        raise LLMError("not_configured", "LLM_PROVIDER=none: the AI agent is off (set LLM_PROVIDER=gemini)")
    if p == "gemini":
        from .gemini import GeminiProvider

        return GeminiProvider(settings.gemini_api_key, settings.llm_model, settings.llm_timeout_seconds,
                              settings.llm_temperature)
    if p == "ollama":
        from .ollama import OllamaProvider

        return OllamaProvider(settings.ollama_base_url, settings.ollama_model or settings.llm_model,
                              max(settings.llm_timeout_seconds, 60))
    if p == "mock":
        import os

        from .mock import MockProvider

        path = os.environ.get("AGENT_MOCK_SCRIPT", "")
        if path:  # UI harness / offline demo only; every answer is marked llm.live=false, is_demo=true
            if "file" not in _TEST_OVERRIDE:
                _TEST_OVERRIDE["file"] = MockProvider.from_file(path)
            return _TEST_OVERRIDE["file"]
        return MockProvider()  # no script: answers not_configured (mock is for tests that inject a script)
    raise LLMError("not_configured", f"Unknown LLM_PROVIDER {p}")


def build_feature_provider(purpose: str, settings, *, api_key: str, model: str, timeout: float):
    """Gemini provider for an existing feature (product photo, food photo, work-log tidy-up, manual rewording)."""
    if purpose in _TEST_OVERRIDE:
        return _TEST_OVERRIDE[purpose]
    from .gemini import GeminiProvider

    return GeminiProvider(api_key or settings.gemini_api_key, model or settings.llm_model, timeout, settings.llm_temperature)


def provider_status(settings) -> dict[str, Any]:
    """Configuration view for /agent/status and diag (never returns the key)."""
    p = settings.llm_provider
    st: dict[str, Any] = {"provider": p, "model": settings.llm_model or None, "max_tool_rounds": settings.llm_max_tool_rounds,
                          "timeout_seconds": settings.llm_timeout_seconds}
    if p == "none":
        return {**st, "available": False, "reason": "LLM_PROVIDER=none (AI agent off)"}
    if p == "gemini":
        if not settings.gemini_api_key:
            return {**st, "available": False, "reason": "BLOCKED: GEMINI_API_KEY REQUIRED"}
        if not settings.llm_model:
            return {**st, "available": False, "reason": "LLM_MODEL not set"}
        try:
            import google.genai  # noqa: F401
        except ImportError:
            return {**st, "available": False, "reason": "google-genai not installed"}
        return {**st, "available": True, "live": True, "reason": "configured (live calls verified only by scripts/agent_live_check.py)"}
    if p == "ollama":
        return {**st, "model": settings.ollama_model or settings.llm_model or None, "available": bool(settings.ollama_model or settings.llm_model),
                "live": True, "reason": "configured (NOT VERIFIED in this PoC)"}
    import os

    return {**st, "available": "agent" in _TEST_OVERRIDE or bool(os.environ.get("AGENT_MOCK_SCRIPT")), "live": False,
            "reason": "mock (tests / UI harness only, not a real model)"}
