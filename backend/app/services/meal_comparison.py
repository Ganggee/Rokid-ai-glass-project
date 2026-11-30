"""Meal sessions: photo storage, items, before/after analysis and nutrition estimate.

Policy (enforced in code, see build_food_result):
* the consumed share is an ESTIMATE from 2D image area;
* grams are computed only when an initial serving weight exists;
* nutrients only when grams AND a per-100 g reference value exist;
* anything assumed or mocked sets is_demo / source=DEMO_* and is listed in assumptions;
* when the comparison is not trustworthy the ratio is null with a reason — no
  plausible-looking number is filled in.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Optional

from .. import errors
from ..db import utcnow, write_transaction
from ..errors import ApiError
from ..vision import baseline_opencv as cvb
from ..vision import optional_food_model as ofm
from ..vision.optional_food_model import plugin_status
from . import nutrition_lookup
from .image_io import IncomingImage

ADDED_FOOD_TOLERANCE = 1.15
LIQUID_CATEGORIES = ("국·탕류", "찌개류", "죽류")
LIQUID_SUFFIXES = ("국", "탕", "찌개", "전골", "수프", "스프", "죽")


def is_liquid(label: str, ref: dict | None) -> bool:
    """Soup/stew/porridge: the surface area seen from above barely changes until the bowl is nearly empty."""
    if ref is not None and (ref.get("category") or "") in LIQUID_CATEGORIES:
        return True
    return label.strip().endswith(LIQUID_SUFFIXES)


def unknown_reason(f: dict) -> str | None:
    """One machine-readable reason why the HUD shows 'n/a' (first missing step wins)."""
    if f["estimated_consumed_ratio"] is None:
        if f.get("liquid_food"):
            return "liquid_food_area_not_reliable"
        for w in f["warnings"]:
            for key in ("after_food_mask_not_detected", "no_region_for_item", "before_area_missing",
                        "no_food_detected_in_before_region",
                        "after_area_larger_than_before", "alignment_failed"):
                if w.startswith(key):
                    return key
        return "comparison_not_trustworthy"
    if f["estimated_consumed_grams"] is None:
        return "initial_serving_grams_unknown"
    if f["kcal"] is None:
        return "no_verified_nutrition_reference"
    return None


def _bbox_of_region(r: dict | None) -> dict | None:
    if not r:
        return None
    if r.get("type") == "bbox":
        return r
    pts = r.get("points") or []
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return {"x": min(xs), "y": min(ys), "w": max(xs) - min(xs), "h": max(ys) - min(ys)}


def _iou(a: dict, b: dict) -> float:
    ix = max(0.0, min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]))
    iy = max(0.0, min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]))
    inter = ix * iy
    union = a["w"] * a["h"] + b["w"] * b["h"] - inter
    return inter / union if union > 0 else 0.0


def _shape_points(r: dict) -> list[list[float]] | None:
    if r.get("type") == "bbox":
        x, y, w, h = r["x"], r["y"], r["w"], r["h"]
        return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]
    pts = r.get("points") or []
    return pts if len(pts) >= 3 else None


def region_shared_fraction(ra: dict | None, rb: dict | None) -> float:
    """Share of the SMALLER region inside the other, using the drawn shapes (rectangle or polygon), not their
    bounding boxes. Independent re-review: two triangles splitting one box, or an L-shape beside a box, have
    overlapping bounding boxes but share no food, and were wrongly excluded from the totals."""
    a, b = (_shape_points(ra) if ra else None), (_shape_points(rb) if rb else None)
    if not a or not b:
        return 0.0
    import cv2
    import numpy as np

    def area(poly):
        q = np.array(poly, dtype=np.float64)
        return abs(float(np.dot(q[:, 0], np.roll(q[:, 1], 1)) - np.dot(q[:, 1], np.roll(q[:, 0], 1)))) / 2

    if area(a) > area(b):
        a, b = b, a  # the canvas covers the SMALLER region: every pixel of the intersection lies inside it (round 4:
    #               a 12 px region inside a 4000 px one was downscaled to ~3 px and scored exactly 0.25)
    pts = np.array(a, dtype=np.float64)
    x0, y0 = np.floor(pts.min(axis=0)).astype(int)
    x1, y1 = np.ceil(pts.max(axis=0)).astype(int)
    scale = 256.0 / max(1, x1 - x0, y1 - y0)  # the smaller region is drawn ~256 px wide, whatever its real size
    shape = (int((y1 - y0) * scale) + 2, int((x1 - x0) * scale) + 2)

    def mask(poly):
        m = np.zeros(shape, np.uint8)
        q = np.round((np.array(poly, dtype=np.float64) - [x0, y0]) * scale).astype(np.int32)
        cv2.fillPoly(m, [q], 1)
        return m

    ma, mb = mask(a), mask(b)  # b is clipped to the canvas by fillPoly
    small = int(ma.sum())
    # edge pixels are shared by touching shapes; erode the intersection by one pixel so touching != overlapping
    inter = cv2.erode((ma & mb), np.ones((3, 3), np.uint8)).sum()
    return float(inter) / small if small > 0 else 0.0


# ------------------------------------------------------------------ sessions
def create_session(conn: sqlite3.Connection, note: Optional[str] = None) -> dict[str, Any]:
    sid = uuid.uuid4().hex
    now = utcnow()
    conn.execute("INSERT INTO meal_sessions(id, status, note, created_at, updated_at) VALUES (?, 'created', ?, ?, ?)",
                 (sid, note, now, now))
    return {"session_id": sid, "status": "created", "created_at": now}


def _session_row(conn, sid):
    row = conn.execute("SELECT * FROM meal_sessions WHERE id = ?", (sid,)).fetchone()
    if row is None:
        raise ApiError(404, errors.NOT_FOUND, "Meal session not found")
    return row


def _image_rows(conn, sid):
    return {r["kind"]: r for r in conn.execute("SELECT * FROM meal_images WHERE session_id = ?", (sid,)).fetchall()}


def _items(conn, sid) -> list[dict[str, Any]]:
    out = []
    for r in conn.execute("SELECT * FROM meal_items WHERE session_id = ? ORDER BY position", (sid,)).fetchall():
        d = {k: r[k] for k in r.keys()}
        d["before_region"] = json.loads(d["before_region"]) if d["before_region"] else None
        d["after_region"] = json.loads(d["after_region"]) if d["after_region"] else None
        out.append(d)
    return out


def get_session(conn: sqlite3.Connection, sid: str) -> dict[str, Any]:
    s = _session_row(conn, sid)
    imgs = _image_rows(conn, sid)
    latest = conn.execute("SELECT id, created_at, analysis_method, is_demo FROM meal_analyses WHERE session_id = ? "
                          "ORDER BY created_at DESC LIMIT 1", (sid,)).fetchone()
    return {
        "session_id": sid,
        "status": s["status"],
        "created_at": s["created_at"],
        "updated_at": s["updated_at"],
        "photos": {k: {"url": f"/api/v1/meals/{sid}/photos/{k}", "width": r["width"], "height": r["height"],
                       "size_bytes": r["size_bytes"], "created_at": r["created_at"],
                       **({"detected_regions": json.loads(r["detected_regions"])} if r["detected_regions"] else {})}
                   for k, r in imgs.items()},
        "items": _items(conn, sid),
        "latest_analysis": dict(latest) if latest else None,
    }


def list_sessions(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT id, status, created_at, updated_at FROM meal_sessions ORDER BY created_at DESC LIMIT ?",
                        (limit,)).fetchall()
    return [{"session_id": r["id"], "status": r["status"], "created_at": r["created_at"], "updated_at": r["updated_at"]}
            for r in rows]


def save_photo(conn: sqlite3.Connection, upload_dir: Path, sid: str, kind: str, image: IncomingImage) -> dict[str, Any]:
    session = _session_row(conn, sid)
    imgs = _image_rows(conn, sid)
    if kind == "after" and "before" not in imgs:
        raise ApiError(409, errors.BEFORE_PHOTO_REQUIRED, "Upload the before-meal photo first")
    clean = image.to_clean_jpeg()
    folder = upload_dir / "meals" / sid
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{kind}.jpg"
    tmp = folder / f".{kind}.{uuid.uuid4().hex}.tmp"
    tmp.write_bytes(clean)
    detected = None
    if kind == "before":
        try:
            detected = cvb.detect_food_regions(clean)
        except Exception:  # candidate detection is a convenience, never a blocker
            detected = []
    now = utcnow()
    with write_transaction(conn):
        conn.execute("DELETE FROM meal_images WHERE session_id = ? AND kind = ?", (sid, kind))
        conn.execute(
            """INSERT INTO meal_images(id, session_id, kind, file_path, mime_type, width, height, size_bytes, sha256,
               detected_regions, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, sid, kind, str(path.relative_to(upload_dir)), "image/jpeg", image.width, image.height,
             len(clean), image.sha256, json.dumps(detected) if detected is not None else None, now),
        )
        new_status = "before_captured" if kind == "before" else "after_captured"
        if kind == "before" and "after" in imgs:
            new_status = "after_captured"  # retake of before keeps the after photo
        conn.execute("UPDATE meal_sessions SET status = ?, updated_at = ? WHERE id = ?", (new_status, now, sid))
        tmp.replace(path)
    result = {"session_id": sid, "kind": kind, "status": new_status, "width": image.width, "height": image.height,
              "stored_bytes": len(clean), "previous_status": session["status"]}
    if kind == "before":
        result["detected_regions"] = detected or []
        result["label_options"] = [{"id": r["id"], "food_name": r["food_name"], "is_demo": r["is_demo"],
                                    "verification": r["verification"]}
                                   for r in nutrition_lookup.hud_label_options(conn)]
        result["note"] = ("Regions are unlabelled colour/texture candidates. White food on white plates is often "
                          "missed; draw regions in the PC admin page if needed.")
    return result


def photo_path(conn, upload_dir: Path, sid: str, kind: str) -> Path:
    _session_row(conn, sid)
    row = _image_rows(conn, sid).get(kind)
    if row is None:
        raise ApiError(404, errors.NOT_FOUND, f"No {kind} photo")
    return upload_dir / row["file_path"]


def set_items(conn: sqlite3.Connection, sid: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    _session_row(conn, sid)
    now = utcnow()
    with write_transaction(conn):
        conn.execute("DELETE FROM meal_items WHERE session_id = ?", (sid,))
        for pos, it in enumerate(items):
            ref_id = it.get("nutrition_ref_id")
            if ref_id and nutrition_lookup.get_reference(conn, ref_id) is None:
                raise ApiError(422, errors.VALIDATION_ERROR, f"Unknown nutrition_ref_id {ref_id}")
            source = it.get("serving_source") or ("user" if it.get("initial_serving_grams") else None)
            conn.execute(
                """INSERT INTO meal_items(id, session_id, position, label, nutrition_ref_id, initial_serving_grams,
                   serving_source, before_region, after_region, created_at, recognition_source, ai_label,
                   region_source, recognition_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uuid.uuid4().hex, sid, pos, it["label"].strip(), ref_id, it.get("initial_serving_grams"), source,
                 json.dumps(it["before_region"]) if it.get("before_region") else None,
                 json.dumps(it["after_region"]) if it.get("after_region") else None, now,
                 it.get("recognition_source") or "manual", it.get("ai_label"),
                 it.get("region_source") or ("manual_or_detected" if it.get("before_region") else None),
                 it.get("recognition_id")),
            )
        conn.execute("UPDATE meal_sessions SET updated_at = ? WHERE id = ?", (now, sid))
    return _items(conn, sid)


def delete_session(conn: sqlite3.Connection, upload_dir: Path, sid: str) -> dict[str, Any]:
    _session_row(conn, sid)
    with write_transaction(conn):
        conn.execute("DELETE FROM meal_sessions WHERE id = ?", (sid,))
    shutil.rmtree(upload_dir / "meals" / sid, ignore_errors=True)
    return {"session_id": sid, "deleted": True}


# ------------------------------------------------------------------ analysis
def _round(v, n=1):
    return None if v is None else round(float(v), n)


# After-photo food area at or below this share of the before area counts as "no food found after": that can be a
# clean plate OR a segmentation miss, so it is never turned into 100 % eaten without the person's confirmation.
AFTER_NOT_DETECTED_SHARE = 0.01
NOT_DETECTED_WARNING = ("after_food_mask_not_detected - not counted as eaten: confirm 'all eaten' or retake the "
                        "after photo")


def build_food_result(label: str, before_px, after_px, initial_g, serving_source, ref, method: str,
                      warnings: list[str], assumptions: list[str], all_eaten_confirmed: bool = False) -> dict[str, Any]:
    remaining = consumed = None
    needs_confirmation = None
    confirmed_used = False
    not_detected = after_px is None or (before_px is not None and before_px > 0
                                        and after_px <= AFTER_NOT_DETECTED_SHARE * before_px)
    if before_px is None or before_px <= 0:
        warnings.append("before_area_missing")
    elif "no_food_detected_in_before_region" in warnings:
        pass
    elif not_detected and all_eaten_confirmed:
        remaining, consumed, confirmed_used = 0.0, 1.0, True
        assumptions.append("no food found in the after photo and the person confirmed it was all eaten")
    elif not_detected:
        warnings[:] = [w for w in warnings if not w.startswith("after_food_mask_not_detected")]
        warnings.append(NOT_DETECTED_WARNING)
        after_px, needs_confirmation = None, "all_eaten"
    else:
        if all_eaten_confirmed:
            warnings.append("all_eaten_confirmation_ignored - food is still visible in the after photo")
        r = after_px / before_px
        if r > ADDED_FOOD_TOLERANCE:
            warnings.append("after_area_larger_than_before (food added, moved, or misaligned) - verification needed")
        else:
            if r > 1.0:
                warnings.append("after_area_slightly_larger_than_before_clamped")
                r = 1.0
            remaining, consumed = r, 1.0 - r
    grams = kcal = carbs = protein = fat = None
    if consumed is not None and initial_g:
        grams = initial_g * consumed
        if serving_source == "demo_assumption":
            assumptions.append(f"initial serving {initial_g:g} g is a DEMO assumption, not a measured weight")
        else:
            assumptions.append(f"initial serving {initial_g:g} g entered by the user (not weighed by the system)")
    elif consumed is not None:
        assumptions.append("initial serving weight not provided -> grams and nutrients not computable")
    if grams is not None and ref is not None:
        def per(v):
            return None if v is None else v * grams / 100.0
        kcal, carbs, protein, fat = (per(ref["kcal_per_100g"]), per(ref["carbs_g_per_100g"]),
                                     per(ref["protein_g_per_100g"]), per(ref["fat_g_per_100g"]))
        assumptions.append(f"nutrients per 100 g from {ref['source']} ({ref['food_name']})"
                           + (" - DEMO mock values" if ref["is_demo"] else ""))
    elif grams is not None:
        assumptions.append("no nutrition reference matched this label -> nutrients not computable")
    assumptions.append("2D image area is used as a proxy for amount; volume, density and hidden food are ignored")
    is_demo = bool((ref and ref["is_demo"]) or serving_source == "demo_assumption")
    return {
        "label": label,
        "before_mask_area_px": _round(before_px, 0),
        "after_mask_area_px": _round(after_px, 0),
        "estimated_remaining_ratio": _round(remaining, 3),
        "estimated_consumed_ratio": _round(consumed, 3),
        "initial_serving_grams": initial_g,
        "estimated_consumed_grams": _round(grams),
        "kcal": _round(kcal),
        "carbs_g": _round(carbs),
        "protein_g": _round(protein),
        "fat_g": _round(fat),
        "source": (ref["source"] if ref else None),
        "nutrition_ref_id": (ref["id"] if ref else None),
        "assumptions": assumptions,
        "warnings": warnings,
        "analysis_method": method,
        "is_demo": is_demo,
        # additive: an undetected after area waits for the person ('all_eaten') instead of becoming 100 %
        "needs_user_confirmation": needs_confirmation,
        "all_eaten_confirmed": confirmed_used,
    }


def analyze(conn: sqlite3.Connection, upload_dir: Path, sid: str, method: str = "auto",
            model_plugin: str = "none", confirmed_all_eaten: list[int] | None = None) -> dict[str, Any]:
    """confirmed_all_eaten: item positions (0-based, order of the items / result foods) the person confirmed as
    completely eaten. Used only for a food with no food found in the after photo."""
    confirmed = set(confirmed_all_eaten or [])
    _session_row(conn, sid)
    imgs = _image_rows(conn, sid)
    if "before" not in imgs or "after" not in imgs:
        raise ApiError(409, errors.PHOTOS_REQUIRED, "Both before and after photos are required")
    before_full = cvb.decode((upload_dir / imgs["before"]["file_path"]).read_bytes())
    after_full = cvb.decode((upload_dir / imgs["after"]["file_path"]).read_bytes())
    before, s_b = cvb.to_proc(before_full)
    after, _ = cvb.to_proc(after_full)
    image_warnings: list[str] = []
    if before_full.shape[:2] != after_full.shape[:2]:
        image_warnings.append("photos_have_different_resolution")
    alignment = cvb.align(before, after)
    if alignment.status != "ok":
        image_warnings.append(f"alignment_failed ({alignment.message}) - results unreliable")
    elif alignment.scale_change and abs(alignment.scale_change - 1.0) > 0.15:
        image_warnings.append("camera_distance_changed_between_photos")
    after_aligned = cvb.warp_to_before(after, alignment, (before.shape[1], before.shape[0]))
    qb, qa = cvb.image_quality(before), cvb.image_quality(after)
    if abs(qb["brightness"] - qa["brightness"]) > 25:
        image_warnings.append("brightness_differs_between_photos")
    for name, q in (("before", qb), ("after", qa)):
        if q["sharpness"] < 30:
            image_warnings.append(f"{name}_photo_blurry")

    model = plugin_status(model_plugin)
    model["requested"], model["used"], model["fallback_reason"] = method == "model", False, None
    method_note = None
    plugin_masks = None
    if method == "model" and not model["available"]:
        method_note = f"model plugin unavailable ({model['reason']}); fell back to OpenCV baseline"
        model["fallback_reason"] = model["reason"]
        image_warnings.append(method_note)
    elif method == "model":
        # pre-merge review MEAL-02: the plugin really segments both photos; any failure -> OpenCV, stated
        try:
            plug = ofm.get_plugin(model_plugin)
            plugin_masks = (plug.masks(before), plug.masks(after_aligned), plug.name)
        except Exception as exc:  # noqa: BLE001 - heavy optional model must never break the analysis
            model["fallback_reason"] = f"plugin failed: {type(exc).__name__}: {str(exc)[:80]}"
            image_warnings.append(f"model plugin failed ({type(exc).__name__}); fell back to OpenCV baseline")

    items = _items(conn, sid)
    foods = []
    if not items:
        # no labels: whole plate from detected candidate regions, nutrients not computable
        detected = json.loads(imgs["before"]["detected_regions"] or "[]")
        items = [{"label": f"UNLABELED-{d['id']}", "before_region": d["region"], "after_region": None,
                  "initial_serving_grams": None, "serving_source": None, "nutrition_ref_id": None} for d in detected]
        if not items:
            image_warnings.append("no_items_and_no_detected_regions - label foods or draw regions")
    methods_used = set()
    for pos, it in enumerate(items):
        warnings: list[str] = []
        assumptions: list[str] = []
        ref = None
        if it.get("nutrition_ref_id"):
            ref = nutrition_lookup.get_reference(conn, it["nutrition_ref_id"])
        elif not it["label"].startswith("UNLABELED"):
            m = nutrition_lookup.match(conn, it["label"])
            ref = m["exact"]
            if ref:
                assumptions.append(f"label '{it['label']}' matched nutrition reference '{ref['food_name']}' by exact name")
            elif m["candidates"]:
                warnings.append("no exact nutrition match; candidates: "
                                + ", ".join(c["food_name"] for c in m["candidates"][:3]) + " - choose one")
        if it.get("before_region") and it.get("after_region") and method in ("auto", "manual", "model"):
            m = cvb.measure_manual(it["before_region"], it["after_region"], alignment)
        elif it.get("before_region") and method != "manual":
            m = None
            if plugin_masks is not None:
                m = ofm.measure_with_plugin(plugin_masks[0], plugin_masks[1],
                                            cvb.region_mask(before.shape, it["before_region"], s_b), plugin_masks[2], s_b)
                if m is None:
                    warnings.append("model_found_no_mask_in_region - OpenCV baseline used for this food")
                elif m.after_area_px is None or m.after_area_px <= AFTER_NOT_DETECTED_SHARE * (m.before_area_px or 0):
                    # model miss in the after photo: check the same region with OpenCV; use it only if it really
                    # sees food left (a 0 px OpenCV result proves nothing either)
                    model["used"] = True
                    cv = cvb.measure_auto_region(before, after_aligned, it["before_region"], s_b)
                    if (cv.before_area_px and cv.after_area_px is not None
                            and cv.after_area_px > AFTER_NOT_DETECTED_SHARE * cv.before_area_px
                            and "no_food_detected_in_before_region" not in cv.warnings):
                        warnings.append("model_found_no_after_mask - OpenCV baseline still sees food left; its "
                                        "estimate is used for this food")
                        m = cv
                else:
                    model["used"] = True
            if m is None:
                m = cvb.measure_auto_region(before, after_aligned, it["before_region"], s_b)
        else:
            m = cvb.RegionMeasurement(None, None, "none",
                                      ["no_region_for_item - draw the food region (manual) or use a detected region"])
        methods_used.add(m.method)
        warnings.extend(m.warnings)
        if alignment.status != "ok" and m.method == "auto_mask_in_region":
            warnings.append("alignment_failed_same_region_compared_unaligned")
        liquid = is_liquid(it["label"], ref)
        if liquid:
            warnings.append("liquid_food_area_not_reliable - the surface seen from above barely shrinks; "
                            "ratio withheld (record the amount manually)")
        b_px, a_px = (None, None) if liquid else (m.before_area_px, m.after_area_px)
        f = build_food_result(it["label"], b_px, a_px, it.get("initial_serving_grams"),
                              it.get("serving_source"), ref, m.method, warnings, assumptions,
                              all_eaten_confirmed=pos in confirmed)
        if liquid:
            f["before_mask_area_px"], f["after_mask_area_px"] = _round(m.before_area_px, 0), _round(m.after_area_px, 0)
            f["warnings"] = [w for w in f["warnings"] if not w.startswith("before_area_missing")]
        # Task 2: evidence fields (additive)
        f["food_name"] = it["label"]
        f["recognition_source"] = it.get("recognition_source") or ("none" if it["label"].startswith("UNLABELED") else "manual")
        f["ai_label"] = it.get("ai_label")
        f["region_source"] = it.get("region_source") or ("detected_unlabeled" if it["label"].startswith("UNLABELED")
                                                          else ("manual_or_detected" if it.get("before_region") else "none"))
        if liquid:
            f["needs_user_confirmation"] = None  # liquids are withheld for their own reason
        f["before_area"], f["after_area"] = f["before_mask_area_px"], f["after_mask_area_px"]
        f["liquid_food"] = liquid
        if f["recognition_source"] == "demo":
            f["is_demo"] = True  # label came from the fixed DEMO reply
        f["_box"] = it.get("before_region") or None
        foods.append(f)

    overlapping: set[int] = set()
    for i, a in enumerate(foods):  # never merge two foods that share an area: warn and keep both (Task 2 P0-B)
        for j in range(i + 1, len(foods)):
            b = foods[j]
            if a["_box"] and b["_box"] and region_shared_fraction(a["_box"], b["_box"]) > 0.25:
                a["warnings"].append(f"region_overlaps_with:{b['label']} - counted separately, verify regions")
                b["warnings"].append(f"region_overlaps_with:{a['label']} - counted separately, verify regions")
                overlapping |= {i, j}
    for i, f in enumerate(foods):
        f.pop("_box", None)
        f["unknown_reason"] = unknown_reason(f)
        # pre-merge review MEAL-03: a shared area must not be summed twice -> both left out of totals until fixed
        f["counted_in_totals"] = i not in overlapping
        src = f.get("recognition_source")
        f["recognition_status"] = ("unlabeled" if f["label"].startswith("UNLABELED") else
                                   "ai_suggested_confirmed" if src in ("on_device_vlm", "external_vlm") else
                                   "demo_suggested_confirmed" if src == "demo" else "manual_label")
        f["intake_status"] = ("not_computable" if f["estimated_consumed_ratio"] is None else
                              "estimated_with_nutrients" if f["kcal"] is not None else
                              "estimated_grams_only" if f["estimated_consumed_grams"] is not None else "ratio_only")
    if overlapping:
        image_warnings.append("overlapping_regions_excluded_from_totals: "
                              + ", ".join(sorted({foods[i]["label"] for i in overlapping})) + " - fix the regions")

    def total(key):
        vals = [f[key] for f in foods if f[key] is not None and f["counted_in_totals"]]
        return round(sum(vals), 1) if vals else None

    totals = {k: total(k) for k in ("estimated_consumed_grams", "kcal", "carbs_g", "protein_g", "fat_g")}
    totals_complete = bool(foods) and all(f["kcal"] is not None and f["counted_in_totals"] for f in foods)
    confidence = "low"
    if alignment.status == "ok" and alignment.inlier_ratio >= 0.4 and not image_warnings \
            and all(not f["warnings"] for f in foods):
        confidence = "medium"  # never 'high': 2D area is a proxy
    analysis_method = "+".join(sorted(methods_used)) or "none"
    result = {
        "analysis_id": uuid.uuid4().hex,
        "session_id": sid,
        "created_at": utcnow(),
        "analysis_method": analysis_method,
        "requested_method": method,
        "model_plugin": model,
        "is_demo": any(f["is_demo"] for f in foods),
        "confidence": confidence,
        "alignment": {"status": alignment.status, "method": alignment.message, "inliers": alignment.inliers,
                      "inlier_ratio": alignment.inlier_ratio, "scale_change": alignment.scale_change},
        "image_quality": {"before": {k: round(v, 1) for k, v in qb.items()}, "after": {k: round(v, 1) for k, v in qa.items()}},
        "warnings": image_warnings,
        "foods": foods,
        "totals": totals,
        "totals_complete": totals_complete,
        # additive: totals are a PARTIAL sum when these foods could not be counted (not computable or overlapping)
        "totals_excluded_foods": [f["label"] for f in foods if f["kcal"] is None or not f["counted_in_totals"]],
        "disclaimer": "Technical PoC estimate from two 2D photos. Not a measurement of intake and not a clinical "
                      "dietary assessment.",
    }
    now = result["created_at"]
    with write_transaction(conn):
        conn.execute("INSERT INTO meal_analyses(id, session_id, analysis_method, is_demo, result_json, created_at) "
                     "VALUES (?,?,?,?,?,?)", (result["analysis_id"], sid, analysis_method, 1 if result["is_demo"] else 0,
                                             json.dumps(result, ensure_ascii=False), now))
        conn.execute("UPDATE meal_sessions SET status = 'analyzed', updated_at = ? WHERE id = ?", (now, sid))
    return result


def latest_result(conn: sqlite3.Connection, sid: str) -> dict[str, Any]:
    _session_row(conn, sid)
    row = conn.execute("SELECT result_json FROM meal_analyses WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
                       (sid,)).fetchone()
    if row is None:
        raise ApiError(404, errors.ANALYSIS_NOT_FOUND, "No analysis yet. POST /analyze first.")
    return json.loads(row["result_json"])
