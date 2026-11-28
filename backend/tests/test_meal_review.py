"""Pre-merge review MEAL-01/02/03: model plugin really used (or honestly not), no double counting of a shared
region, recognition vs intake status reported separately, provider auth failure distinguished.
Synthetic trays only; the fake plugin stands in for SAM 2 (no torch / weights here)."""
from __future__ import annotations

import io
import json
import urllib.error


from backend.app.services import food_vision as fv
from backend.app.vision import optional_food_model as ofm

from .synthetic_meal import encode_jpeg, render_meal
from .test_food_vision import api  # noqa: F401 - fixture


class FakeSam:
    """Returns one mask = the food pixels of the synthetic kimchi (by colour), like a class-agnostic segmenter."""
    name = "fakesam"
    calls = 0

    def available(self):
        return True, "ok"

    def masks(self, image_bgr):
        FakeSam.calls += 1
        b, g, r = image_bgr[..., 0].astype(int), image_bgr[..., 1].astype(int), image_bgr[..., 2].astype(int)
        red = (r > 140) & (g < 110) & (b < 110)
        return [{"mask": red, "label": None, "score": 0.9}]


class BrokenSam(FakeSam):
    name = "brokensam"

    def masks(self, image_bgr):
        raise RuntimeError("CUDA out of memory")


def _meal(c, items_fn):
    b, a, truth = render_meal(seed=7)
    sid = c.post("/api/v1/meals/sessions", json={}).json()["session_id"]
    c.post(f"/api/v1/meals/{sid}/photos/before", files={"file": ("b.jpg", encode_jpeg(b), "image/jpeg")})
    c.post(f"/api/v1/meals/{sid}/items", json={"items": items_fn(truth)})
    c.post(f"/api/v1/meals/{sid}/photos/after", files={"file": ("a.jpg", encode_jpeg(a), "image/jpeg")})
    return sid, truth


def test_model_method_really_uses_the_plugin_masks(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ofm, "get_plugin", lambda name: FakeSam() if name == "fakesam" else None)
    FakeSam.calls = 0
    c = api(food_model_plugin="fakesam")
    sid, truth = _meal(c, lambda t: [{"label": "배추김치", "before_region": t["김치"]["bbox"]}])
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={"method": "model"}).json()
    f = res["foods"][0]
    assert FakeSam.calls == 2                                    # before + aligned after
    assert f["analysis_method"] == "model_mask_fakesam" and res["model_plugin"]["used"] is True
    assert abs(f["estimated_consumed_ratio"] - truth["김치"]["eaten_ratio"]) < 0.15
    auto = c.post(f"/api/v1/meals/{sid}/analyze", json={"method": "auto"}).json()
    assert auto["foods"][0]["analysis_method"] == "auto_mask_in_region" and auto["model_plugin"]["used"] is False


def test_model_unavailable_or_failing_falls_back_and_says_so(api, monkeypatch):  # noqa: F811
    c = api()
    sid, _ = _meal(c, lambda t: [{"label": "배추김치", "before_region": t["김치"]["bbox"]}])
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={"method": "model"}).json()
    assert res["model_plugin"]["used"] is False and res["foods"][0]["analysis_method"] == "auto_mask_in_region"
    assert "FOOD_MODEL_PLUGIN=none" in res["model_plugin"]["fallback_reason"]
    monkeypatch.setattr(ofm, "get_plugin", lambda name: BrokenSam() if name == "brokensam" else None)
    c2 = api(food_model_plugin="brokensam")
    sid2, _ = _meal(c2, lambda t: [{"label": "배추김치", "before_region": t["김치"]["bbox"]}])
    res2 = c2.post(f"/api/v1/meals/{sid2}/analyze", json={"method": "model"}).json()
    assert res2["model_plugin"]["used"] is False and "RuntimeError" in res2["model_plugin"]["fallback_reason"]
    assert res2["foods"][0]["analysis_method"] == "auto_mask_in_region" and res2["foods"][0]["estimated_consumed_ratio"] is not None


def test_shared_region_is_not_double_counted_in_totals(api):  # noqa: F811
    c = api()
    sid, truth = _meal(c, lambda t: [
        {"label": "배추김치", "before_region": t["김치"]["bbox"], "initial_serving_grams": 100, "serving_source": "user"},
        {"label": "배추김치", "before_region": t["김치"]["bbox"], "initial_serving_grams": 100, "serving_source": "user"}])
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={}).json()
    a, b = res["foods"]
    assert a["kcal"] is not None and b["kcal"] is not None                      # each still shown
    assert a["counted_in_totals"] is False and b["counted_in_totals"] is False   # but not summed twice
    assert res["totals"]["kcal"] is None and res["totals_complete"] is False
    assert any("overlap" in w for w in res["warnings"])


def test_small_region_inside_a_big_one_is_not_double_counted(api):  # noqa: F811
    c = api()

    def items(t):
        big = {"type": "bbox", "x": 600, "y": 50, "w": 900, "h": 950}  # contains the kimchi box; IoU only ~0.13
        return [{"label": "배추김치", "before_region": t["김치"]["bbox"], "initial_serving_grams": 100, "serving_source": "user"},
                {"label": "배추김치", "before_region": big, "initial_serving_grams": 100, "serving_source": "user"}]

    sid, truth = _meal(c, items)
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={}).json()
    assert [f["counted_in_totals"] for f in res["foods"]] == [False, False]
    assert res["totals_complete"] is False and any("overlap" in w for w in res["warnings"])


def test_separate_polygon_regions_are_not_called_overlapping(api):  # noqa: F811
    """Independent re-review: overlap used polygon bounding boxes, so two triangles splitting one box were excluded."""
    c = api()

    def items(t):
        b = t["김치"]["bbox"]
        x0, y0, x1, y1 = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
        tri1 = {"type": "polygon", "points": [[x0, y0], [x1, y0], [x0, y1]]}
        tri2 = {"type": "polygon", "points": [[x1, y0], [x1, y1], [x0, y1]]}
        return [{"label": "배추김치", "before_region": tri1, "initial_serving_grams": 50, "serving_source": "user"},
                {"label": "쌀밥", "before_region": tri2, "initial_serving_grams": 50, "serving_source": "user"}]

    sid, truth = _meal(c, items)
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={}).json()
    assert [f["counted_in_totals"] for f in res["foods"]] == [True, True]
    assert not any("overlap" in w for w in res["warnings"])


def test_same_food_in_two_separate_places_is_two_items(api):  # noqa: F811
    c = api()
    sid, truth = _meal(c, lambda t: [
        {"label": "배추김치", "before_region": t["김치"]["bbox"], "initial_serving_grams": 50, "serving_source": "user"},
        {"label": "배추김치", "before_region": t["계란"]["bbox"], "initial_serving_grams": 50, "serving_source": "user"}])
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={}).json()
    a, b = res["foods"]
    assert a["counted_in_totals"] and b["counted_in_totals"]
    assert a["estimated_consumed_ratio"] != b["estimated_consumed_ratio"]       # measured separately, not merged
    assert res["totals"]["kcal"] == round(a["kcal"] + b["kcal"], 1)


def test_recognition_and_intake_status_are_separate(api):  # noqa: F811
    c = api()
    sid, truth = _meal(c, lambda t: [
        {"label": "배추김치", "before_region": t["김치"]["bbox"], "initial_serving_grams": 100, "serving_source": "user",
         "recognition_source": "on_device_vlm", "ai_label": "배추김치"},
        {"label": "쌀밥", "recognition_source": "manual"},
        {"label": "미역국", "before_region": t["계란"]["bbox"], "recognition_source": "external_vlm", "ai_label": "미역국"}])
    k, rice, soup = c.post(f"/api/v1/meals/{sid}/analyze", json={}).json()["foods"]
    assert (k["recognition_status"], k["intake_status"]) == ("ai_suggested_confirmed", "estimated_with_nutrients")
    assert (rice["recognition_status"], rice["intake_status"]) == ("manual_label", "not_computable")
    assert (soup["recognition_status"], soup["intake_status"]) == ("ai_suggested_confirmed", "not_computable")


def test_food_vision_single_food_and_same_food_twice():
    one = fv.validate_reply('{"foods":[{"temp_id":"F1","label_ko":"비빔밥","location_hint":"center"}]}')
    assert one["status"] == "ok" and len(one["foods"]) == 1
    two = fv.validate_reply('{"foods":[{"temp_id":"F1","label_ko":"김치"},{"temp_id":"F2","label_ko":"김치"}]}')
    assert [f["temp_id"] for f in two["foods"]] == ["F1", "F2"] and any("same_label_twice" in w for w in two["warnings"])


def test_auth_failure_is_its_own_status():
    def err(code):
        return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b"{}"))

    assert fv._classify_http(err(401)) == "auth_failed" and fv._classify_http(err(403)) == "auth_failed"
    assert fv._classify_http(err(404)) == "model_unavailable"
    assert "auth_failed" in fv.STATUSES


def test_mock_and_real_are_distinguishable(api):  # noqa: F811
    c = api(food_vision_provider="mock", food_vision_mock_json=json.dumps({"foods": [{"label_ko": "김치"}]}))
    b, _, _ = render_meal(seed=7)
    sid = c.post("/api/v1/meals/sessions", json={}).json()["session_id"]
    c.post(f"/api/v1/meals/{sid}/photos/before", files={"file": ("b.jpg", encode_jpeg(b), "image/jpeg")})
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "auto"}).json()
    assert r["recognition_source"] == "demo" and r["is_demo"] and r["ai_mode"] == "AI_DEMO"
    cap = c.get("/api/v1/meals/vision-capabilities").json()["external"]
    assert cap["is_demo"] is True and "DEMO" in cap["reason"]
