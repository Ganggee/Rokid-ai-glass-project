"""Gemini for the EXISTING single-purpose LLM features (product photo, food photo, work-log tidy-up, manual
rewording). Each feature keeps its own prompt and its own strict validation of the reply; only the transport is
shared. Returns (status, text) so the callers' existing failure handling (fallback to rules / extractive / manual)
stays unchanged. Status values: ok | not_configured | auth_failed | rate_limited | timeout | network |
model_unavailable | bad_request | bad_response | blocked | provider_error.
"""
from __future__ import annotations

from .base import ImagePart, LLMError
from .factory import build_feature_provider


def gemini_text(purpose: str, settings, *, api_key: str, model: str, timeout: float, system: str, user: str,
                image_jpeg: bytes | None = None) -> tuple[str, str | None]:
    try:
        provider = build_feature_provider(purpose, settings, api_key=api_key, model=model, timeout=timeout)
        images = [ImagePart("image/jpeg", image_jpeg)] if image_jpeg else None
        return "ok", provider.generate_text(system, user, images=images).text
    except LLMError as exc:
        return exc.kind, None
