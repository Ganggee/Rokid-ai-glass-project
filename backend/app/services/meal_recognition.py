"""Meal-session food recognition (Task 2 P0-A/P0-B): validate a model reply, match nutrition names, link the
foods to the OpenCV candidate regions of the before photo, store the attempt. Nothing here writes meal items:
the wearer confirms on the HUD and the page then calls POST /items (existing contract)."""
from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from .. import errors
from ..db import utcnow, write_transaction
from ..errors import ApiError
from . import food_vision as fv
from . import nutrition_lookup

FALLBACK_STATUSES = ("model_unavailable", "auth_failed", "image_unsupported", "prompt_error", "timeout", "invalid_json", "refused",
                     "provider_error", "disabled")
_DEVICE_TO_STATUS = {"MODEL_UNAVAILABLE": "model_unavailable", "IMAGE_UNSUPPORTED": "image_unsupported",
                     "PROMPT_ERROR": "prompt_error", "TIMEOUT": "timeout", "INVALID_JSON": "invalid_json",
                     "REFUSED": "refused", "CAMERA_CANCELLED": "disabled", "UNKNOWN": "provider_error"}
NOTE = ("Food NAME candidates from a general multimodal model. Not a trained food classifier, not a measurement: "
        "confirm or change each food on the HUD. Grams and calories are never taken from the model.")


def capabilities(settings, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    ext = fv.status(settings)
    return {
        "order": ["on_device_vlm", "external_vlm", "manual"],
        "on_device": {"api": "LanguageModel (language-model module)", "checked_by": "device",
                      "note": "availability() only says a model config exists; image input is checked by a real "
                              "image prompt (NOT VERIFIED on RV101 here)"},
        "external": ext,
        "ai_server": "ON" if ext["available"] else "OFF",
        "prompt_version": fv.PROMPT_VERSION,
        "prompt": fv.build_prompt(conn),
        "image_max_side": settings.food_vision_image_max_side,
        "statuses": list(fv.STATUSES),
    }


def _before(conn, upload_dir: Path, sid: str):
    if conn.execute("SELECT 1 FROM meal_sessions WHERE id = ?", (sid,)).fetchone() is None:
        raise ApiError(404, errors.NOT_FOUND, "Meal session not found")
    row = conn.execute("SELECT * FROM meal_images WHERE session_id = ? AND kind = 'before'", (sid,)).fetchone()
    if row is None:
        raise ApiError(409, errors.BEFORE_PHOTO_REQUIRED, "Upload the before-meal photo first")
    return row


def _process(conn, row, text: str) -> dict[str, Any]:
    v = fv.validate_reply(text)
    fv.attach_nutrition(conn, v["foods"])
    detected = json.loads(row["detected_regions"] or "[]")
    v["unlabeled_regions"] = fv.link_regions(v["foods"], detected, row["width"], row["height"])
    return v


def recognize(conn: sqlite3.Connection, settings, upload_dir: Path, sid: str, *, source: str,
              raw_text: str | None = None, device_status: str | None = None, latency_ms: int | None = None,
              model: str | None = None, fallback_external: bool = True) -> dict[str, Any]:
    """source: on_device_vlm (raw_text or device_status from the glasses) | external_vlm | auto.
    An on-device failure falls back to the server provider when one is configured (fallback_external)."""
    row = _before(conn, upload_dir, sid)
    attempts: list[dict[str, Any]] = []
    result: dict[str, Any] | None = None
    used_source = None
    raw_kept = None

    if source == "on_device_vlm":
        if raw_text:
            v = _process(conn, row, raw_text)
            attempts.append({"source": "on_device_vlm", "status": v["status"], "latency_ms": latency_ms, "model": model})
            raw_kept = raw_text
            if v["status"] in ("ok", "no_food"):
                result, used_source = v, "on_device_vlm"
        else:
            st = _DEVICE_TO_STATUS.get(device_status or "UNKNOWN", "provider_error")
            attempts.append({"source": "on_device_vlm", "status": st, "latency_ms": latency_ms, "device_status": device_status})
    if result is None and (source in ("external_vlm", "auto") or (source == "on_device_vlm" and fallback_external)):
        ext = fv.recognize_external(conn, settings, (upload_dir / row["file_path"]).read_bytes())
        src = "demo" if ext["is_demo"] else "external_vlm"
        if ext["status"] == "ok":
            v = _process(conn, row, ext["text"])
            attempts.append({"source": src, "status": v["status"], "latency_ms": ext["latency_ms"],
                             "provider": settings.food_vision_provider})
            raw_kept = ext["text"]
            if v["status"] in ("ok", "no_food"):
                result, used_source = v, src
        else:
            attempts.append({"source": src, "status": ext["status"], "latency_ms": ext["latency_ms"], "error": ext["error"],
                             "provider": settings.food_vision_provider})

    if result is None:
        failed = [a["status"] for a in attempts if a["status"] != "disabled"]
        last = failed[0] if failed else "disabled"  # the real failure, not "server AI off"
        result = {"status": last, "foods": [], "dropped": [], "image_issues": [], "warnings": [],
                  "unlabeled_regions": json.loads(row["detected_regions"] or "[]")}
        used_source = "manual"
    rid = uuid.uuid4().hex
    is_demo = used_source == "demo"
    out = {
        "recognition_id": rid, "session_id": sid, "status": result["status"], "recognition_source": used_source,
        "ai_mode": "AI_OFF_MANUAL" if used_source == "manual" else ("AI_DEMO" if is_demo else "AI_ON"),
        "is_demo": is_demo, "foods": result["foods"], "dropped": result["dropped"],
        "image_issues": result["image_issues"], "warnings": result["warnings"],
        "unlabeled_regions": result["unlabeled_regions"], "attempts": attempts,
        "label_options": [{"id": r["id"], "food_name": r["food_name"], "is_demo": r["is_demo"]}
                          for r in nutrition_lookup.hud_label_options(conn)],
        "note": NOTE,
    }
    if any(i in ("person_visible", "face_visible", "document_visible", "screen_visible") for i in out["image_issues"]):
        out["warnings"].append("privacy: a person, face, document or screen may be visible - retake with the tray only")
    with write_transaction(conn):
        conn.execute("INSERT INTO meal_recognitions(id, session_id, source, provider, status, latency_ms, result_json, "
                     "raw_excerpt, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (rid, sid, used_source, settings.food_vision_provider if used_source in ("external_vlm", "demo") else None,
                      out["status"], next((a["latency_ms"] for a in attempts if a["source"] == used_source), None),
                      json.dumps({k: out[k] for k in ("foods", "dropped", "image_issues", "warnings", "attempts")},
                                 ensure_ascii=False), (raw_kept or "")[:1000] or None, utcnow()))
    return out


def list_recognitions(conn: sqlite3.Connection, sid: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT id, source, provider, status, latency_ms, created_at FROM meal_recognitions "
                        "WHERE session_id = ? ORDER BY created_at DESC", (sid,)).fetchall()
    return [dict(r) for r in rows]
