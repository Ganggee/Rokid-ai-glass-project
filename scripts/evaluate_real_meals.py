"""Evaluate the meal pipeline on CONSENTED real tray photos against a running server (Task 2 P1).

    python scripts/evaluate_real_meals.py --dataset <dir> --base-url http://127.0.0.1:8000 --token $API_TOKEN \
        --out reports/real_meal_eval.json
    python scripts/evaluate_real_meals.py --dataset <dir> --check     # validate the annotation file only

<dir>/annotations.csv (template: sample-data/real-meal-eval/annotations_template.csv), one row per FOOD:
    set_id, before_file, after_file, consent, food_label, initial_serving_grams, consumed_grams_weighed,
    eaten_ratio_reference, notes
* consent must be "yes" for every row of a set, otherwise the set is skipped (photos are never uploaded).
* Reference values are what the person measured (scale) or judged; leave them empty if unknown.
  Empty references stay empty in the report: nothing is estimated to fill them.

What runs: server-side recognition (POST /recognize-foods source=auto, i.e. FOOD_VISION_PROVIDER). The on-device
LanguageModel cannot be driven from a PC; measure it on RV101 with docs/task2-real-device-test.md.
Photos stay in <dir>; the server copy is deleted after each set (DELETE /meals/{sid}) unless --keep.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

import _bootstrap  # noqa: F401

FIELDS = ("set_id", "before_file", "after_file", "consent", "food_label", "initial_serving_grams",
          "consumed_grams_weighed", "eaten_ratio_reference", "notes")


def _num(v: str | None) -> float | None:
    v = (v or "").strip()
    if not v:
        return None
    return float(v)


def load_dataset(folder: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """-> ({set_id: {before, after, foods:[...]}}, problems). Sets without consent are excluded and reported."""
    problems: list[str] = []
    path = folder / "annotations.csv"
    if not path.exists():
        return {}, [f"{path} not found"]
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        missing = [f for f in FIELDS if f not in (reader.fieldnames or [])]
        if missing:
            return {}, [f"annotations.csv is missing columns: {', '.join(missing)}"]
        rows = list(reader)
    sets: dict[str, dict[str, Any]] = {}
    no_consent: set[str] = set()
    for n, r in enumerate(rows, start=2):
        sid = (r["set_id"] or "").strip()
        if not sid:
            problems.append(f"row {n}: set_id empty")
            continue
        if (r["consent"] or "").strip().lower() != "yes":
            no_consent.add(sid)
            continue
        s = sets.setdefault(sid, {"before": (r["before_file"] or "").strip(), "after": (r["after_file"] or "").strip(),
                                  "foods": []})
        try:
            food = {"label": (r["food_label"] or "").strip(), "grams": _num(r["initial_serving_grams"]),
                    "weighed": _num(r["consumed_grams_weighed"]), "ratio_ref": _num(r["eaten_ratio_reference"])}
        except ValueError as exc:
            problems.append(f"row {n}: not a number ({exc})")
            continue
        if not food["label"]:
            problems.append(f"row {n}: food_label empty")
            continue
        if food["ratio_ref"] is not None and not 0 <= food["ratio_ref"] <= 1:
            problems.append(f"row {n}: eaten_ratio_reference must be 0..1")
            continue
        s["foods"].append(food)
    for sid in sorted(no_consent):
        sets.pop(sid, None)
        problems.append(f"set {sid}: consent is not 'yes' -> skipped, photos not uploaded")
    for sid, s in list(sets.items()):
        for k in ("before", "after"):
            if not s[k] or not (folder / s[k]).is_file():
                problems.append(f"set {sid}: {k}_file '{s[k]}' not found")
                sets.pop(sid)
                break
    return sets, problems


class HttpClient:
    def __init__(self, base_url: str, token: str, timeout: float = 120):
        self.base, self.token, self.timeout = base_url.rstrip("/"), token, timeout

    def _do(self, method: str, path: str, body: bytes | None, ctype: str | None) -> tuple[int, Any]:
        headers = {"Authorization": "Bearer " + self.token}
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - operator-provided URL
                return resp.status, json.loads(resp.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8") or "null")

    def json(self, method: str, path: str, payload: Any = None) -> tuple[int, Any]:
        return self._do(method, path, None if payload is None else json.dumps(payload).encode(), "application/json")

    def image(self, path: str, data: bytes) -> tuple[int, Any]:
        return self._do("POST", path, data, "image/jpeg")


def _norm(s: str | None) -> str:
    return "".join((s or "").split()).lower()


def _hit(truth: str, food: dict[str, Any]) -> tuple[bool, bool]:
    """(top1, top3): truth equals the model label (top1) or any of label/alternatives/nutrition names (top3)."""
    t = _norm(truth)
    names = [food["label_ko"]] + list(food.get("alternatives") or [])
    n = food.get("nutrition") or {}
    names += [n.get("exact_name")] + [c["food_name"] for c in n.get("candidates") or []]
    return _norm(food["label_ko"]) == t, any(_norm(x) == t for x in names if x)


def evaluate_set(client, folder: Path, set_id: str, s: dict[str, Any], keep: bool = False) -> dict[str, Any]:
    row: dict[str, Any] = {"set_id": set_id, "upload_ok": False, "recognition_status": None, "recognition_source": None,
                           "latency_ms": None, "candidates": 0, "foods": []}
    code, sess = client.json("POST", "/api/v1/meals/sessions", {"note": f"eval {set_id}"})
    if code not in (200, 201):
        row["error"] = f"session HTTP {code}"
        return row
    sid = sess["session_id"]
    try:
        code, up = client.image(f"/api/v1/meals/{sid}/photos/before", (folder / s["before"]).read_bytes())
        if code != 200:
            row["error"] = f"before upload HTTP {code}"
            return row
        row["upload_ok"] = True
        t0 = time.monotonic()
        code, rec = client.json("POST", f"/api/v1/meals/{sid}/recognize-foods", {"source": "auto"})
        if code != 200:
            row["error"] = f"recognize HTTP {code}"
            return row
        row["latency_ms"] = next((a.get("latency_ms") for a in rec["attempts"] if a.get("latency_ms") is not None),
                                 int((time.monotonic() - t0) * 1000))
        row.update(recognition_status=rec["status"], recognition_source=rec["recognition_source"], candidates=len(rec["foods"]))
        items, used = [], set()
        for f in s["foods"]:
            best = None
            for ai in rec["foods"]:
                if ai["temp_id"] in used:
                    continue
                top1, top3 = _hit(f["label"], ai)
                if top3 and (best is None or (top1 and not best[1])):
                    best = (ai, top1, top3)
            fr = {"label": f["label"], "top1": bool(best and best[1]), "top3": bool(best), "region_linked": False,
                  "region_source": None}
            item: dict[str, Any] = {"label": f["label"], "recognition_source": "manual"}
            if best:
                used.add(best[0]["temp_id"])
                item.update(recognition_source=rec["recognition_source"], ai_label=best[0]["label_ko"],
                            region_source=best[0]["region_source"])
                if best[0].get("region"):
                    item["before_region"] = best[0]["region"]
                    fr["region_linked"] = best[0]["region_source"].startswith("opencv_detected")
                    fr["region_source"] = best[0]["region_source"]
            if f["grams"]:
                item.update(initial_serving_grams=f["grams"], serving_source="user")
            items.append(item)
            row["foods"].append(fr)
        if not items:
            return row
        client.json("POST", f"/api/v1/meals/{sid}/items", {"items": items})
        code, _ = client.image(f"/api/v1/meals/{sid}/photos/after", (folder / s["after"]).read_bytes())
        if code != 200:
            row["error"] = f"after upload HTTP {code}"
            return row
        code, res = client.json("POST", f"/api/v1/meals/{sid}/analyze", {})
        if code != 200:
            row["error"] = f"analyze HTTP {code}"
            return row
        row["alignment"] = res["alignment"]["status"]
        for fr, f, out in zip(row["foods"], s["foods"], res["foods"]):
            fr.update(ratio=out["estimated_consumed_ratio"], grams=out["estimated_consumed_grams"],
                      unknown_reason=out["unknown_reason"], ratio_ref=f["ratio_ref"], weighed=f["weighed"])
            fr["ratio_abs_error"] = (round(abs(out["estimated_consumed_ratio"] - f["ratio_ref"]), 3)
                                     if out["estimated_consumed_ratio"] is not None and f["ratio_ref"] is not None else None)
            fr["grams_abs_error"] = (round(abs(out["estimated_consumed_grams"] - f["weighed"]), 1)
                                     if out["estimated_consumed_grams"] is not None and f["weighed"] is not None else None)
        return row
    finally:
        if not keep:
            client.json("DELETE", f"/api/v1/meals/{sid}")


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    foods = [f for r in rows for f in r["foods"]]
    lat = [r["latency_ms"] for r in rows if r["latency_ms"] is not None and r["recognition_source"] != "manual"]
    errs = [f["ratio_abs_error"] for f in foods if f.get("ratio_abs_error") is not None]
    gerrs = [f["grams_abs_error"] for f in foods if f.get("grams_abs_error") is not None]
    reasons: dict[str, int] = {}
    for f in foods:
        if f.get("unknown_reason"):
            reasons[f["unknown_reason"]] = reasons.get(f["unknown_reason"], 0) + 1
    return {
        "sets": len(rows),
        "upload_success_rate": _rate(sum(r["upload_ok"] for r in rows), len(rows)),
        "candidate_generated_rate": _rate(sum(1 for r in rows if r["candidates"] > 0), len(rows)),
        "auto_to_manual_rate": _rate(sum(1 for r in rows if r["recognition_source"] == "manual"), len(rows)),
        "label_top1_rate": _rate(sum(f["top1"] for f in foods), len(foods)),
        "label_top3_rate": _rate(sum(f["top3"] for f in foods), len(foods)),
        "region_linked_rate": _rate(sum(f["region_linked"] for f in foods), len(foods)),
        "alignment_ok_rate": _rate(sum(1 for r in rows if r.get("alignment") == "ok"),
                                   sum(1 for r in rows if "alignment" in r)),
        "recognition_latency_ms": {"median": statistics.median(lat) if lat else None, "max": max(lat) if lat else None,
                                   "n": len(lat)},
        "ratio_abs_error": {"median": statistics.median(errs) if errs else None, "n": len(errs)},
        "grams_abs_error": {"median": statistics.median(gerrs) if gerrs else None, "n": len(gerrs)},
        "unmeasurable_by_reason": reasons,
        "camera_capture_success_rate": None,  # measured on the device only (docs/task2-real-device-test.md)
        "note": "Only the consented sets in this dataset, server-side recognition. Empty = not measured.",
    }


def main(argv=None, client_factory: Callable[..., Any] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dataset", required=True, type=Path)
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    p.add_argument("--token", default="")
    p.add_argument("--out", type=Path)
    p.add_argument("--check", action="store_true", help="validate annotations only, upload nothing")
    p.add_argument("--keep", action="store_true", help="keep the server sessions (default: deleted)")
    a = p.parse_args(argv)
    sets, problems = load_dataset(a.dataset)
    for msg in problems:
        print("WARN ", msg, file=sys.stderr)
    print(f"{len(sets)} consented set(s) ready")
    if a.check or not sets:
        return 0 if sets else 1
    client = client_factory() if client_factory else HttpClient(a.base_url, a.token)
    rows = [evaluate_set(client, a.dataset, sid, s, keep=a.keep) for sid, s in sorted(sets.items())]
    report = {"run_id": uuid.uuid4().hex[:8], "summary": summarize(rows), "sets": rows, "problems": problems}
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text, encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
