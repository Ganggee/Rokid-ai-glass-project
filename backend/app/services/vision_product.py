"""Optional multimodal "which catalog product is this?" step (Task 1 P1-A, third stage).

This is NOT a trained product classifier and not "AI Vision complete". It asks an existing
multimodal model to pick up to 3 products from the current catalog and explain why. The answer
is only a candidate list: unknown IDs are dropped, nothing is matched automatically, and the
wearer must pick a product and then still confirm the stock change.

Providers
- ``none``      (default) stage skipped, reported as unavailable
- ``mock``      returns ``VISION_MOCK_JSON`` through the same validation (tests, UI demo; DEMO)
- ``anthropic`` Messages API with an image block. NOT VERIFIED in this PoC: outbound access to
                the API was not available where this was written.
"""
from __future__ import annotations

import base64
import io
import json
import re
import sqlite3
import urllib.error
import urllib.request
from typing import Any

from . import inventory_service as inv

MAX_CANDIDATES = 3
CONFIDENCE = ("high", "medium", "low")


def status(settings) -> dict[str, Any]:
    p = settings.vision_provider
    if p == "none":
        return {"provider": "none", "available": False, "reason": "VISION_PROVIDER=none (stage skipped)"}
    if p == "mock":
        return {"provider": "mock", "available": True, "reason": "fixed VISION_MOCK_JSON reply (DEMO)", "is_demo": True}
    if not settings.vision_api_key:
        return {"provider": p, "available": False, "reason": "VISION_API_KEY / ANTHROPIC_API_KEY not set"}
    return {"provider": p, "available": True, "reason": "configured (NOT VERIFIED in this PoC)", "model": settings.vision_model}


def _catalog(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT product_id, product_name, category, aliases FROM products ORDER BY product_id").fetchall()
    return [{"product_id": r["product_id"], "product_name": r["product_name"], "category": r["category"],
             "aliases": [a for a in (r["aliases"] or "").split(";") if a][:6]} for r in rows]


def _prompt(catalog: list[dict[str, Any]]) -> str:
    return (
        "You see one photo taken by smart glasses in a storage room. Which products from this catalog could it show?\n"
        "Rules: choose ONLY product_id values from the catalog; at most 3; if you cannot tell, return an empty list. "
        "Do not guess from the catalog alone. Reply with JSON only, no prose:\n"
        '{"candidates": [{"product_id": "...", "confidence": "high|medium|low", "reason": "<= 80 chars, what you saw"}]}\n'
        "Catalog:\n" + json.dumps(catalog, ensure_ascii=False)
    )


def _jpeg_b64(image_bytes: bytes, max_side: int = 1024) -> str:
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((max_side, max_side))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=85)
    return base64.b64encode(out.getvalue()).decode()


def _call_anthropic(settings, image_bytes: bytes, prompt: str) -> str:
    body = json.dumps({
        "model": settings.vision_model, "max_tokens": 400,
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _jpeg_b64(image_bytes)}},
            {"type": "text", "text": prompt},
        ]}],
    }).encode()
    req = urllib.request.Request(settings.vision_api_url, data=body, method="POST", headers={
        "content-type": "application/json", "x-api-key": settings.vision_api_key, "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(req, timeout=settings.vision_timeout_seconds) as resp:  # noqa: S310 (configured https URL)
        payload = json.loads(resp.read().decode("utf-8"))
    return "".join(part.get("text", "") for part in payload.get("content", []) if part.get("type") == "text")


def parse_reply(conn: sqlite3.Connection, text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate a model reply. Returns (candidates, ignored_ids). Never raises on bad model output."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return [], []
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return [], []
    out, ignored, seen = [], [], set()
    for c in (data.get("candidates") or [])[: MAX_CANDIDATES * 3]:
        if not isinstance(c, dict):
            continue
        pid = str(c.get("product_id") or "").strip()
        if not pid or pid in seen:
            continue
        try:
            product = inv.get_product(conn, pid)
        except Exception:
            ignored.append(pid[:60])
            continue
        seen.add(pid)
        conf = str(c.get("confidence") or "low").lower()
        out.append({"product": product, "confidence": conf if conf in CONFIDENCE else "low",
                    "reason": str(c.get("reason") or "")[:120], "source": "vision"})
        if len(out) == MAX_CANDIDATES:
            break
    return out, ignored


def suggest(conn: sqlite3.Connection, image_bytes: bytes, settings) -> dict[str, Any]:
    st = status(settings)
    if not st["available"]:
        return {**st, "candidates": [], "ignored_ids": [], "error": None}
    try:
        if settings.vision_provider == "mock":
            text = settings.vision_mock_json or '{"candidates": []}'
        elif settings.vision_provider == "gemini":  # candidates are still checked against the DB by parse_reply()
            from ..agent.llm.feature_calls import gemini_text

            jpeg = base64.b64decode(_jpeg_b64(image_bytes))
            st_, text = gemini_text("vision", settings, api_key=settings.vision_api_key, model=settings.vision_model,
                                    timeout=settings.vision_timeout_seconds, system="",
                                    user=_prompt(_catalog(conn)), image_jpeg=jpeg)
            if st_ != "ok":
                return {**st, "candidates": [], "ignored_ids": [], "error": st_}
        else:
            text = _call_anthropic(settings, image_bytes, _prompt(_catalog(conn)))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {**st, "candidates": [], "ignored_ids": [], "error": type(exc).__name__}
    candidates, ignored = parse_reply(conn, text)
    return {**st, "candidates": candidates, "ignored_ids": ignored, "error": None}
