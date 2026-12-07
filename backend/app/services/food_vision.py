"""Food NAME candidates from one meal photo with an existing multimodal model (Task 2 P0-A).

What this is: a prompt + strict validator around a general multimodal model, so the wearer does not have
to type food names. What it is NOT: a trained food classifier, a segmenter, or a weight estimator.

* Sources (recognition_source): ``on_device_vlm`` (AIUI ``LanguageModel`` on the glasses; the device sends
  the raw reply here for validation), ``external_vlm`` (this server calls a provider), ``demo`` (mock provider,
  fixed reply) and ``manual`` (no AI).
* Every reply goes through :func:`validate_reply`: invalid JSON, refusals, duplicate IDs, out-of-range boxes,
  non-food objects and any numbers the model volunteers (grams, kcal) are removed. The model's confidence word
  is kept as a label only — it is not a probability.
* Boxes are HINTS. They are linked to the OpenCV candidate regions (:func:`link_regions`); a box alone is never
  used as a ground-truth mask.
* Names are matched to the nutrition table with the existing exact-only rule (``nutrition_lookup.match``).

Providers (FOOD_VISION_PROVIDER): none (default) | mock | anthropic | openai_compatible. Real providers are
NOT VERIFIED in this PoC: no API key / outbound access was available where this was written.
"""
from __future__ import annotations

import base64
import io
import json
import math
import re
import socket
import sqlite3
import time
import urllib.error
import urllib.request
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import nutrition_lookup

PROMPT_VERSION = "food-v1"
MAX_FOODS = 8
LOCATIONS = ("top-left", "top-center", "top-right", "center-left", "center", "center-right",
             "bottom-left", "bottom-center", "bottom-right")
IMAGE_ISSUES = ("person_visible", "face_visible", "document_visible", "screen_visible", "not_a_meal",
                "too_dark", "blurry", "partial_view")
STATUSES = ("ok", "no_food", "invalid_json", "refused", "image_unsupported", "model_unavailable", "auth_failed",
            "timeout", "prompt_error", "provider_error", "disabled")
DEVICE_ERRORS = ("MODEL_UNAVAILABLE", "IMAGE_UNSUPPORTED", "PROMPT_ERROR", "TIMEOUT", "INVALID_JSON", "REFUSED",
                 "CAMERA_CANCELLED", "UNKNOWN")
NON_FOOD = {
    "접시", "그릇", "식판", "쟁반", "숟가락", "수저", "젓가락", "포크", "나이프", "칼", "컵", "물컵", "물", "냅킨", "휴지",
    "물티슈", "사람", "손", "얼굴", "핸드폰", "휴대폰", "스마트폰", "영수증", "약", "약봉투", "서류", "종이", "식탁", "테이블",
    "tray", "plate", "bowl", "dish", "spoon", "chopsticks", "fork", "knife", "cup", "glass", "napkin", "tissue",
    "hand", "person", "face", "phone", "table", "paper", "receipt",
}
_NUMERIC_KEYS = ("grams", "gram", "g", "weight", "weight_g", "kcal", "calories", "calorie", "carbs", "protein", "fat",
                 "portion_g", "serving_g", "amount")
_REFUSAL = re.compile(r"(sorry|can't help|cannot help|unable to|i can(no|')t|not able to|죄송|도와드릴 수 없|할 수 없)", re.I)
_NO_IMAGE = re.compile(r"(can(no|')t see (the |an |any )?image|no image|cannot view|unable to (see|view) (the )?image|"
                       r"이미지를 (볼|확인할) 수 없|사진을 (볼|확인할) 수 없|이미지가 (없|첨부되지))", re.I)

BASE_PROMPT = (
    "You see ONE photo of a meal tray or plate taken by smart glasses. List every distinct food you can see "
    "(a tray usually has several).\n"
    "Rules:\n"
    "- label_ko: the dish name in Korean as commonly written (e.g. 쌀밥, 배추김치, 미역국). If unsure, add up to 2 "
    "alternatives.\n"
    "- Do NOT estimate weight, grams, portion size, calories or nutrients.\n"
    "- Do NOT list plates, bowls, trays, cutlery, cups, napkins, people or text as foods.\n"
    "- If no food is visible, return an empty foods list.\n"
    "- location_hint: one of top-left, top-center, top-right, center-left, center, center-right, bottom-left, "
    "bottom-center, bottom-right.\n"
    "- bbox_normalized: [x, y, width, height] as fractions 0..1 of the image, or null if unsure.\n"
    "- confidence_label: likely or uncertain.\n"
    "- image_issues: add person_visible, face_visible, document_visible or screen_visible if such things are "
    "visible; not_a_meal, too_dark, blurry or partial_view if relevant.\n"
    "Reply with JSON only, no prose:\n"
    '{"foods":[{"temp_id":"F1","label_ko":"쌀밥","alternatives":["잡곡밥"],"location_hint":"top-left",'
    '"bbox_normalized":[0.05,0.1,0.3,0.3],"confidence_label":"uncertain","evidence":"<= 60 chars, what you saw"}],'
    '"image_issues":[]}'
)


def build_prompt(conn: sqlite3.Connection | None = None, max_names: int = 80) -> str:
    """BASE_PROMPT (also embedded in aiui-agent/lib/food-vision-client.js) + the table's names as spelling help.
    The model is told to use a listed name only for the SAME dish, so a similar dish is not silently renamed."""
    if conn is None:
        return BASE_PROMPT
    names: list[str] = []
    for r in nutrition_lookup.list_references(conn):
        if r["food_name"] not in names:
            names.append(r["food_name"])
        if len(names) >= max_names:
            break
    if not names:
        return BASE_PROMPT
    return (BASE_PROMPT + "\nSpelling help: if a food is exactly one of these dishes, use this name; otherwise write "
            "the dish's own name (never pick a different dish from this list): " + ", ".join(names))


# ------------------------------------------------------------------ validation
class FoodCandidate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    temp_id: Optional[str] = None
    label_ko: str = Field(min_length=1, max_length=40)
    alternatives: list[str] = Field(default_factory=list)
    location_hint: Optional[str] = None
    bbox_normalized: Optional[Any] = None
    confidence_label: Optional[str] = None
    evidence: Optional[str] = None
    is_food: Optional[bool] = None

    @field_validator("label_ko", mode="before")
    @classmethod
    def _label(cls, v):
        return str(v).strip() if v is not None else v


def _bbox(v) -> tuple[list[float] | None, str | None]:
    if v is None:
        return None, None
    try:
        if isinstance(v, dict):
            v = [v.get("x"), v.get("y"), v.get("w", v.get("width")), v.get("h", v.get("height"))]
        x, y, w, h = (float(t) for t in v)
    except (TypeError, ValueError, OverflowError):  # round 5: a 400-digit integer -> OverflowError -> HTTP 500
        return None, "bbox_unreadable_dropped"
    if not all(math.isfinite(t) for t in (x, y, w, h)):
        return None, "bbox_unreadable_dropped"
    if not (0 <= x <= 1 and 0 <= y <= 1 and w > 0 and h > 0 and x + w <= 1.02 and y + h <= 1.02):
        return None, "bbox_out_of_range_dropped"
    out = [round(x, 4), round(y, 4), round(min(w, 1 - x), 4), round(min(h, 1 - y), 4)]
    if out[2] <= 0 or out[3] <= 0:  # round 6: clamped / rounded to a 0-size box -> later rejected (422) at confirm
        return None, "bbox_too_small_dropped"
    return out, None


def _extract_json(text: str) -> Any:
    s = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    starts = [i for i in (s.find("{"), s.find("[")) if i >= 0]
    if not starts:
        raise ValueError("no JSON")
    start = min(starts)
    opener = s[start]
    closer = "}" if opener == "{" else "]"
    end = s.rfind(closer)
    if end <= start:
        raise ValueError("unterminated JSON")
    try:
        return json.loads(s[start:end + 1])
    except RecursionError as exc:  # independent review round 5: 100k nested '[' from a model reply -> HTTP 500
        raise ValueError("JSON nested too deeply") from exc


def validate_reply(text: str) -> dict[str, Any]:
    """Model text -> {status, foods, dropped, image_issues, warnings}. Never raises on model output."""
    res: dict[str, Any] = {"status": "ok", "foods": [], "dropped": [], "image_issues": [], "warnings": []}
    try:
        data = _extract_json(text)
    except ValueError:
        t = text or ""
        res["status"] = "image_unsupported" if _NO_IMAGE.search(t) else ("refused" if _REFUSAL.search(t) else "invalid_json")
        return res
    if isinstance(data, list):
        raw_foods, issues = data, []
    elif isinstance(data, dict):
        raw_foods, issues = data.get("foods"), data.get("image_issues") or []
        if raw_foods is None:
            res["status"] = "invalid_json"
            res["warnings"].append("reply has no 'foods' list")
            return res
    else:
        res["status"] = "invalid_json"
        return res
    if not isinstance(raw_foods, list):
        res["status"] = "invalid_json"
        return res
    res["image_issues"] = [i for i in (issues if isinstance(issues, list) else []) if i in IMAGE_ISSUES]
    seen_ids: set[str] = set()
    seen_labels: set[str] = set()
    numbers_ignored = False
    for n, raw in enumerate(raw_foods, start=1):
        if not isinstance(raw, dict):
            res["dropped"].append({"reason": "not_an_object"})
            continue
        if any(k in raw for k in _NUMERIC_KEYS):
            numbers_ignored = True
        try:
            c = FoodCandidate.model_validate(raw)
        except ValidationError:
            res["dropped"].append({"reason": "invalid_item", "label": str(raw.get("label_ko") or "")[:40]})
            continue
        label = c.label_ko
        if c.is_food is False or label.lower() in NON_FOOD:
            res["dropped"].append({"reason": "not_food", "label": label})
            continue
        tid = (str(c.temp_id).strip()[:8] if c.temp_id else "") or f"F{n}"
        if tid in seen_ids:
            res["dropped"].append({"reason": "duplicate_id", "label": label, "temp_id": tid})
            continue
        if label in seen_labels:
            res["warnings"].append(f"same_label_twice:{label} (kept both - check on the HUD)")
        if len(res["foods"]) >= MAX_FOODS:
            res["dropped"].append({"reason": "too_many", "label": label})
            continue
        bbox, bwarn = _bbox(c.bbox_normalized)
        warnings = [bwarn] if bwarn else []
        loc = c.location_hint if c.location_hint in LOCATIONS else None
        if c.location_hint and loc is None:
            warnings.append("location_hint_unknown_dropped")
        alts = []
        for a in c.alternatives[:5]:
            a = str(a).strip()[:40]
            if a and a != label and a not in alts and a.lower() not in NON_FOOD:
                alts.append(a)
        conf = str(c.confidence_label or "").lower()
        seen_ids.add(tid)
        seen_labels.add(label)
        res["foods"].append({
            "temp_id": tid, "label_ko": label, "alternatives": alts[:3], "location_hint": loc,
            "bbox_normalized": bbox, "confidence_label": "likely" if conf in ("likely", "high") else "uncertain",
            "evidence": (str(c.evidence).strip()[:120] if c.evidence else None), "warnings": warnings,
        })
    if numbers_ignored:
        res["warnings"].append("model_numbers_ignored (grams/kcal from a photo are not used)")
    if not res["foods"]:
        res["status"] = "no_food"
    return res


# ------------------------------------------------------------------ nutrition + regions
def attach_nutrition(conn: sqlite3.Connection, foods: list[dict[str, Any]]) -> None:
    """Exact match only for the label itself (existing rule); everything else is a candidate for the wearer."""
    for f in foods:
        m = nutrition_lookup.match(conn, f["label_ko"], limit=3)
        exact = m["exact"]
        cands = [{"id": r["id"], "food_name": r["food_name"], "is_demo": r["is_demo"], "verification": r["verification"]}
                 for r in m["candidates"][:3]]
        for alt in f["alternatives"]:
            e = nutrition_lookup.match(conn, alt, limit=1)["exact"]
            if e and all(c["id"] != e["id"] for c in cands) and (not exact or exact["id"] != e["id"]):
                cands.append({"id": e["id"], "food_name": e["food_name"], "is_demo": e["is_demo"],
                              "verification": e["verification"], "via_alternative": alt})
        f["nutrition"] = {
            "exact_ref_id": exact["id"] if exact else None,
            "exact_name": exact["food_name"] if exact else None,
            "exact_is_demo": bool(exact["is_demo"]) if exact else None,
            "candidates": cands[:4],
            "note": None if exact else "no exact nutrition match - choose a candidate or keep without nutrients",
        }


def _box_px(b: list[float], w: int, h: int) -> dict[str, float]:
    return {"type": "bbox", "x": round(b[0] * w, 1), "y": round(b[1] * h, 1), "w": round(b[2] * w, 1), "h": round(b[3] * h, 1)}


def _iou(a: dict, b: dict) -> float:
    ix = max(0.0, min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]))
    iy = max(0.0, min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]))
    inter = ix * iy
    union = a["w"] * a["h"] + b["w"] * b["h"] - inter
    return inter / union if union > 0 else 0.0


def _center_in(a: dict, b: dict) -> bool:
    cx, cy = a["x"] + a["w"] / 2, a["y"] + a["h"] / 2
    return b["x"] <= cx <= b["x"] + b["w"] and b["y"] <= cy <= b["y"] + b["h"]


def _hint_to_detected(loc: str | None) -> str | None:
    """Detected regions use a 2x3 grid (top|bottom x left|center|right). 'center*' rows are ambiguous."""
    if not loc or loc.startswith("center"):
        return None
    return loc


def link_regions(foods: list[dict[str, Any]], detected: list[dict[str, Any]], width: int, height: int) -> list[dict]:
    """Attach a before-photo region to each food. One detected region per food; never merge two foods.
    Returns the detected regions left unassigned (the wearer can still label them manually)."""
    used: dict[str, str] = {}
    pairs = []
    for f in foods:
        f["region"], f["region_id"], f["region_source"] = None, None, "none"
        if f["bbox_normalized"]:
            fb = _box_px(f["bbox_normalized"], width, height)
            for d in detected:
                s = _iou(fb, d["region"])
                if s >= 0.1 or _center_in(fb, d["region"]):
                    pairs.append((max(s, 0.1), f, d))
    pairs.sort(key=lambda t: -t[0])
    for _, f, d in pairs:
        if f["region_id"] or d["id"] in used:
            continue
        f["region"], f["region_id"], f["region_source"] = d["region"], d["id"], "opencv_detected_via_vlm_bbox"
        used[d["id"]] = f["temp_id"]
    for f in foods:
        if f["region_id"]:
            continue
        want = _hint_to_detected(f["location_hint"])
        same = [d for d in detected if want and d.get("position") == want and d["id"] not in used]
        if len(same) == 1:
            d = same[0]
            f["region"], f["region_id"], f["region_source"] = d["region"], d["id"], "opencv_detected_via_location_hint"
            used[d["id"]] = f["temp_id"]
            continue
        if f["bbox_normalized"]:
            f["region"], f["region_source"] = _box_px(f["bbox_normalized"], width, height), "vlm_bbox_hint"
            f["warnings"].append("region_is_model_box_hint - verify; not an exact food outline")
            hit = [d["id"] for d in detected if _iou(f["region"], d["region"]) >= 0.1 and d["id"] in used]
            if hit:
                f["warnings"].append(f"overlaps_region_of:{used[hit[0]]} - counted separately, check on the HUD")
        else:
            f["warnings"].append("no_region_linked - pick a region or draw one on the PC admin page")
    for i, a in enumerate(foods):
        for b in foods[i + 1:]:
            if a["region"] and b["region"] and a["region_id"] != b["region_id"] and _iou(a["region"], b["region"]) > 0.25:
                a["warnings"].append(f"region_overlaps:{b['temp_id']}")
                b["warnings"].append(f"region_overlaps:{a['temp_id']}")
    return [d for d in detected if d["id"] not in used]


# ------------------------------------------------------------------ providers
def status(settings) -> dict[str, Any]:
    p = settings.food_vision_provider
    if p == "none":
        return {"provider": "none", "available": False, "reason": "FOOD_VISION_PROVIDER=none (AI OFF on the server)"}
    if p == "mock":
        return {"provider": "mock", "available": True, "is_demo": True,
                "reason": "fixed FOOD_VISION_MOCK_JSON reply (DEMO - not a real recognition)"}
    if not settings.food_vision_api_key:
        return {"provider": p, "available": False, "reason": "FOOD_VISION_API_KEY not set"}
    return {"provider": p, "available": True, "model": settings.food_vision_model,
            "reason": "configured (NOT VERIFIED in this PoC)"}


def vision_jpeg(image_bytes: bytes, max_side: int = 768, quality: int = 80) -> tuple[bytes, int, int]:
    """Downscaled, metadata-free JPEG for model calls (smaller upload, no EXIF/GPS)."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((max_side, max_side))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=quality)
        return out.getvalue(), img.width, img.height


def _post(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - configured https URL
        return json.loads(resp.read().decode("utf-8"))


def _call(settings, jpeg: bytes, prompt: str) -> str:
    b64 = base64.b64encode(jpeg).decode()
    if settings.food_vision_provider == "anthropic":
        payload = _post(settings.food_vision_api_url or "https://api.anthropic.com/v1/messages", {
            "model": settings.food_vision_model, "max_tokens": 800,
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                {"type": "text", "text": prompt}]}],
        }, {"x-api-key": settings.food_vision_api_key, "anthropic-version": "2023-06-01"}, settings.food_vision_timeout_seconds)
        return "".join(p.get("text", "") for p in payload.get("content", []) if p.get("type") == "text")
    payload = _post(settings.food_vision_api_url, {  # openai_compatible: chat-completions with an image_url part
        "model": settings.food_vision_model, "max_tokens": 800,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}]}],
    }, {"authorization": "Bearer " + settings.food_vision_api_key}, settings.food_vision_timeout_seconds)
    return str(((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or "")


def _classify_http(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", "replace")[:400].lower()
    except Exception:  # noqa: BLE001
        body = ""
    if exc.code == 400 and ("image" in body or "vision" in body or "multimodal" in body):
        return "image_unsupported"
    if exc.code in (401, 403):
        return "auth_failed"  # wrong / expired key - not the same as 'no model'
    if exc.code == 404:
        return "model_unavailable"
    if exc.code == 400:
        return "prompt_error"
    return "provider_error"


def recognize_external(conn: sqlite3.Connection, settings, image_bytes: bytes) -> dict[str, Any]:
    """Call the configured provider. Returns {status, text, latency_ms, error, is_demo}."""
    st = status(settings)
    if not st["available"]:
        return {"status": "disabled", "text": None, "latency_ms": None, "error": st["reason"], "is_demo": False}
    t0 = time.monotonic()
    if settings.food_vision_provider == "mock":
        return {"status": "ok", "text": settings.food_vision_mock_json or '{"foods": []}', "latency_ms": 0,
                "error": None, "is_demo": True}
    if settings.food_vision_provider == "gemini":  # reply validated by validate_reply() like any provider
        from ..agent.llm.feature_calls import gemini_text

        try:
            jpeg, _, _ = vision_jpeg(image_bytes, settings.food_vision_image_max_side)
        except (OSError, ValueError) as exc:
            return {"status": "provider_error", "text": None, "latency_ms": 0, "error": type(exc).__name__, "is_demo": False}
        st_, text_ = gemini_text("food_vision", settings, api_key=settings.food_vision_api_key,
                                 model=settings.food_vision_model, timeout=settings.food_vision_timeout_seconds,
                                 system="", user=build_prompt(conn), image_jpeg=jpeg)
        ms = int((time.monotonic() - t0) * 1000)
        if st_ != "ok":
            mapped = {"not_configured": "disabled", "bad_request": "prompt_error", "network": "provider_error",
                      "rate_limited": "provider_error", "bad_response": "provider_error", "blocked": "refused",
                      "unsupported": "image_unsupported"}.get(st_, st_)
            return {"status": mapped, "text": None, "latency_ms": ms, "error": st_, "is_demo": False}
        return {"status": "ok", "text": text_, "latency_ms": ms, "error": None, "is_demo": False}
    try:
        jpeg, _, _ = vision_jpeg(image_bytes, settings.food_vision_image_max_side)
        text = _call(settings, jpeg, build_prompt(conn))
    except urllib.error.HTTPError as exc:
        return {"status": _classify_http(exc), "text": None, "latency_ms": int((time.monotonic() - t0) * 1000),
                "error": f"HTTP {exc.code}", "is_demo": False}
    except (TimeoutError, socket.timeout) as exc:
        return {"status": "timeout", "text": None, "latency_ms": int((time.monotonic() - t0) * 1000),
                "error": type(exc).__name__, "is_demo": False}
    except urllib.error.URLError as exc:
        timed_out = isinstance(exc.reason, (TimeoutError, socket.timeout)) or "timed out" in str(exc.reason)
        return {"status": "timeout" if timed_out else "provider_error", "text": None,
                "latency_ms": int((time.monotonic() - t0) * 1000), "error": type(exc).__name__, "is_demo": False}
    except (OSError, ValueError) as exc:
        return {"status": "provider_error", "text": None, "latency_ms": int((time.monotonic() - t0) * 1000),
                "error": type(exc).__name__, "is_demo": False}
    return {"status": "ok", "text": text, "latency_ms": int((time.monotonic() - t0) * 1000), "error": None, "is_demo": False}
