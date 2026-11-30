"""Optional photo candidates for a work log (pre-merge review WORKLOG-01).

Attaching a photo is NOT analysing it. Analysis runs only when the person asks for it (structure with
analyze_photos=true) AND WORKLOG_VISION_PROVIDER is set; default none = "attached only".
* provider: none | mock (fixed reply, DEMO) | food_vision (reuse the FOOD_VISION_* provider and key)
* output: short candidates of what is VISIBLE (label text, product names, visible state), kept apart from the
  spoken text in visual_observation_candidates. They become part of the record only if the person moves them
  to observations on the HUD / admin page.
* never: causes of a fault, whether something was done, numbers not printed on a label (dropped by the filter).
* photos the person marked sensitive (privacy_flag) are skipped. Failures never block the text work log.
"""
from __future__ import annotations

import json
import re
import urllib.error
from pathlib import Path
from typing import Any

from . import food_vision as fv

PROMPT = (
    "This photo was attached to a field work note about medical-device demo equipment. List ONLY what is visible: "
    "printed label text, product names on the item or box, and visible condition (e.g. box open, cable visible). "
    "Do not guess causes, do not say whether something was repaired, replaced or completed, do not estimate counts "
    "that are not printed. If a person, face, patient data or a document is visible, set privacy_issue=true and list "
    "nothing else. Reply JSON only: {\"labels_seen\": [], \"product_names_seen\": [], \"visible_state\": [], "
    "\"privacy_issue\": false}"
)
_FORBIDDEN = re.compile(r"(원인|때문|완료|교체됨|교체했|수리됨|수리했|조치됨|조치했|고장\s*난\s*이유|caused|because|repaired|"
                        r"replaced|fixed|completed)", re.I)
MAX_PER_KIND = 5


def status(settings) -> dict[str, Any]:
    p = settings.worklog_vision_provider
    if p == "none":
        return {"provider": "none", "available": False, "reason": "WORKLOG_VISION_PROVIDER=none: photos are attached only"}
    if p == "mock":
        return {"provider": "mock", "available": True, "is_demo": True, "reason": "fixed WORKLOG_VISION_MOCK_JSON (DEMO)"}
    st = fv.status(settings)
    return {"provider": "food_vision:" + st["provider"], "available": st["available"] and st["provider"] not in ("none", "mock"),
            "reason": st["reason"]}


def parse(text: str) -> tuple[list[str], list[str], bool]:
    """-> (candidates, dropped, privacy_issue). Raises ValueError for non-JSON."""
    data = fv._extract_json(text)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    out, dropped = [], []
    for kind, label in (("labels_seen", "라벨"), ("product_names_seen", "제품명"), ("visible_state", "보이는 상태")):
        vals = data.get(kind) or []
        if not isinstance(vals, list):
            continue
        for v in vals[:MAX_PER_KIND]:
            v = str(v).strip()[:80]
            if not v:
                continue
            if _FORBIDDEN.search(v):
                dropped.append(v)
                continue
            out.append(f"{label}: {v}")
    return out, dropped, bool(data.get("privacy_issue"))


def _call(settings, jpeg: bytes) -> str:
    if settings.worklog_vision_provider == "mock":
        return settings.worklog_vision_mock_json or "{}"
    return fv._call(settings, jpeg, PROMPT)  # FOOD_VISION_PROVIDER credentials (anthropic / openai_compatible)


def analyze(settings, photos: list[dict[str, Any]], upload_dir: Path) -> dict[str, Any]:
    """photos: rows with id, position, file_path, privacy_flag. Returns {status, candidates, ...}."""
    st = status(settings)
    res: dict[str, Any] = {"status": "disabled", "provider": st["provider"], "is_demo": bool(st.get("is_demo")),
                           "analyzed_photo_ids": [], "skipped_photo_ids": [], "candidates": [], "dropped": [],
                           "warnings": [], "note": "Photo candidates are not facts until you move them to observations."}
    if not st["available"]:
        res["warnings"].append(f"photo_ai_off: {st['reason']}")
        return res
    if not photos:
        res["status"] = "no_photos"
        return res
    errors = 0
    for p in photos:
        if p["privacy_flag"] or not p["file_path"]:
            res["skipped_photo_ids"].append(p["id"])
            continue
        try:
            jpeg, _, _ = fv.vision_jpeg((upload_dir / p["file_path"]).read_bytes(), settings.food_vision_image_max_side)
            cands, dropped, privacy = parse(_call(settings, jpeg))
        except urllib.error.HTTPError as exc:
            errors += 1
            res["warnings"].append(f"photo {p['position'] + 1}: {fv._classify_http(exc)}")
            continue
        except (ValueError, json.JSONDecodeError):
            errors += 1
            res["warnings"].append(f"photo {p['position'] + 1}: invalid_json")
            continue
        except (OSError, TimeoutError) as exc:
            errors += 1
            res["warnings"].append(f"photo {p['position'] + 1}: {type(exc).__name__}")
            continue
        res["analyzed_photo_ids"].append(p["id"])
        if privacy:
            res["warnings"].append(f"photo {p['position'] + 1}: privacy_issue - remove or retake this photo")
            continue
        res["candidates"] += [f"[사진 {p['position'] + 1}] {c}" for c in cands]
        res["dropped"] += dropped
    res["candidates"] = res["candidates"][:10]
    res["status"] = "ok" if res["analyzed_photo_ids"] else ("failed" if errors else "skipped")
    return res


def mismatch_warnings(candidates: list[str], product_candidates: list[str]) -> list[str]:
    """Voice names one product family, the photo shows another -> ask the person (never pick one)."""
    from .worklog_parser import FAMILIES

    seen = {name for name, keys in FAMILIES for c in candidates if any(k in c.lower() for k in keys)}
    said = set(product_candidates)
    if seen and said and not (seen & said):
        return [f"photo_voice_mismatch: photo shows {', '.join(sorted(seen))}, description says "
                f"{', '.join(sorted(said))} - check which is right"]
    return []
