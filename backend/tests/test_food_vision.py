"""Task 2 P0-A/P0-B: food-name candidates from a multimodal reply (validator, providers, session API, region
linking, analysis evidence). Synthetic tray images only (tests/synthetic_meal.py) — says nothing about real photos."""
from __future__ import annotations

import json

import pytest

from backend.app.services import food_vision as fv

from .synthetic_meal import H, W, encode_jpeg, render_meal

# boxes drawn around the synthetic foods (normalised), like a model would roughly return
BOX = {
    "rice": [round((430 - 170) / W, 3), round((420 - 130) / H, 3), round(340 / W, 3), round(260 / H, 3)],
    "kimchi": [round((1080 - 150) / W, 3), round((400 - 110) / H, 3), round(300 / W, 3), round(220 / H, 3)],
    "egg": [round((450 - 140) / W, 3), round((820 - 110) / H, 3), round(280 / W, 3), round(220 / H, 3)],
}
REPLY = {
    "foods": [
        {"temp_id": "F1", "label_ko": "쌀밥", "alternatives": ["잡곡밥", "쌀밥"], "location_hint": "top-left",
         "bbox_normalized": BOX["rice"], "confidence_label": "likely", "evidence": "white grains in a bowl"},
        {"temp_id": "F2", "label_ko": "배추김치", "alternatives": [], "location_hint": "top-right",
         "bbox_normalized": BOX["kimchi"], "confidence_label": "high", "evidence": "red cabbage"},
        {"temp_id": "F3", "label_ko": "계란후라이", "alternatives": ["삶은달걀"], "location_hint": "bottom-left",
         "bbox_normalized": BOX["egg"], "confidence_label": "uncertain", "grams": 50},
        {"temp_id": "F4", "label_ko": "샐러드", "location_hint": "bottom-right", "bbox_normalized": None},
        {"temp_id": "F5", "label_ko": "숟가락", "location_hint": "bottom-center"},
        {"temp_id": "F2", "label_ko": "깍두기"},
        {"temp_id": "F6", "label_ko": "미역국", "bbox_normalized": [0.9, 0.9, 0.5, 0.5]},
    ],
    "image_issues": ["blurry", "made_up_issue"],
}


# ------------------------------------------------------------------ validator
def test_validator_keeps_foods_and_drops_bad_items():
    v = fv.validate_reply(json.dumps(REPLY, ensure_ascii=False))
    assert v["status"] == "ok"
    assert [f["temp_id"] for f in v["foods"]] == ["F1", "F2", "F3", "F4", "F6"]
    reasons = sorted(d["reason"] for d in v["dropped"])
    assert reasons == ["duplicate_id", "not_food"]
    f1, f2, f3, _, f6 = v["foods"]
    assert f1["alternatives"] == ["잡곡밥"]                        # own label removed from alternatives
    assert f2["confidence_label"] == "likely" and f3["confidence_label"] == "uncertain"  # words, not probabilities
    assert f6["bbox_normalized"] is None and "bbox_out_of_range_dropped" in f6["warnings"]
    assert "grams" not in f3 and any("model_numbers_ignored" in w for w in v["warnings"])
    assert v["image_issues"] == ["blurry"]


@pytest.mark.parametrize("text,status", [
    ("not json at all", "invalid_json"),
    ('{"foods": [', "invalid_json"),
    ('{"items": []}', "invalid_json"),
    ('{"foods": []}', "no_food"),
    ("[]", "no_food"),
    ("Sorry, I can't help with that.", "refused"),
    ("I cannot see any image in this message.", "image_unsupported"),
    ("죄송하지만 이미지를 볼 수 없습니다.", "image_unsupported"),
    ('```json\n{"foods":[{"label_ko":"쌀밥"}]}\n```', "ok"),
    ('Here you go: [{"label_ko": "김치"}] hope it helps', "ok"),
    ('{"foods": [{"label_ko": ""}, {"label_ko": "접시"}, 3]}', "no_food"),
])
def test_validator_statuses(text, status):
    assert fv.validate_reply(text)["status"] == status


def test_validator_limits_and_ids():
    many = {"foods": [{"label_ko": f"음식{i}"} for i in range(12)]}
    v = fv.validate_reply(json.dumps(many, ensure_ascii=False))
    assert len(v["foods"]) == fv.MAX_FOODS and [f["temp_id"] for f in v["foods"]][:2] == ["F1", "F2"]
    assert sum(1 for d in v["dropped"] if d["reason"] == "too_many") == 4
    v = fv.validate_reply('{"foods":[{"label_ko":"김치","bbox_normalized":{"x":0.1,"y":0.1,"w":0.2,"h":0.2}}]}')
    assert v["foods"][0]["bbox_normalized"] == [0.1, 0.1, 0.2, 0.2]
    v = fv.validate_reply('{"foods":[{"label_ko":"김치","location_hint":"somewhere"}]}')
    assert v["foods"][0]["location_hint"] is None


def test_prompt_matches_device_copy():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[2] / "aiui-agent" / "lib" / "food-vision-client.js").read_text(encoding="utf-8")
    start = js.index("export const BASE_PROMPT = ") + len("export const BASE_PROMPT = ")
    device_prompt = json.loads(js[start:js.index(";\n", start)])
    assert device_prompt == fv.BASE_PROMPT, "aiui-agent/lib/food-vision-client.js BASE_PROMPT drifted from the server"


# ------------------------------------------------------------------ session API
def _settings(tmp_path, **kw):
    from backend.app.config import load_settings

    from .conftest import TOKEN

    return load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "f.sqlite3",
                         upload_dir=tmp_path / "u", **kw)


@pytest.fixture()
def api(tmp_path):
    from fastapi.testclient import TestClient

    from backend.app.main import create_app

    from .conftest import AUTH, seed

    def make(**kw):
        s = _settings(tmp_path / str(len(list(tmp_path.iterdir()))), **kw)
        seed(s.database_path)
        c = TestClient(create_app(s))
        c.__enter__()
        c.headers.update(AUTH)
        made.append(c)
        return c

    made: list = []
    yield make
    for c in made:
        c.__exit__(None, None, None)


def _meal(c, before=True):
    b, a, truth = render_meal(seed=7)
    sid = c.post("/api/v1/meals/sessions", json={}).json()["session_id"]
    up = None
    if before:
        up = c.post(f"/api/v1/meals/{sid}/photos/before?vision_image=1",
                    files={"file": ("b.jpg", encode_jpeg(b), "image/jpeg")}).json()
    return sid, up, encode_jpeg(a), truth


def test_capabilities_ai_off_by_default(api):
    c = api()
    cap = c.get("/api/v1/meals/vision-capabilities").json()
    assert cap["ai_server"] == "OFF" and cap["external"]["provider"] == "none"
    assert cap["order"] == ["on_device_vlm", "external_vlm", "manual"] and cap["prompt"].startswith(fv.BASE_PROMPT)
    assert "쌀밥" in cap["prompt"]  # spelling help from the nutrition table


def test_before_upload_returns_small_vision_image(api):
    c = api()
    _, up, _, _ = _meal(c)
    vi = up["vision_image"]
    assert vi["mime_type"] == "image/jpeg" and max(vi["width"], vi["height"]) == 768 and vi["bytes"] < 200_000
    assert len(vi["base64"]) > 1000


def test_on_device_reply_validated_matched_and_linked(api):
    c = api()
    sid, up, _, _ = _meal(c)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={
        "source": "on_device_vlm", "raw_text": json.dumps(REPLY, ensure_ascii=False), "latency_ms": 2400,
        "model": "host-default"}).json()
    assert r["status"] == "ok" and r["recognition_source"] == "on_device_vlm" and r["ai_mode"] == "AI_ON"
    foods = {f["temp_id"]: f for f in r["foods"]}
    assert foods["F1"]["nutrition"]["exact_name"] == "쌀밥"
    assert foods["F2"]["nutrition"]["exact_name"] == "배추김치"
    assert foods["F3"]["nutrition"]["exact_ref_id"] is None             # 계란후라이 not in the table -> no guess
    assert any(cand.get("via_alternative") == "삶은달걀" for cand in foods["F3"]["nutrition"]["candidates"])
    assert foods["F2"]["region_source"] == "opencv_detected_via_vlm_bbox" and foods["F2"]["region_id"]
    linked = [f["region_id"] for f in r["foods"] if f["region_id"]]
    assert len(linked) == len(set(linked))                               # one detected region per food
    # rice on a white plate is often not detected: it keeps the model box as a HINT and says so
    if foods["F1"]["region_source"] == "vlm_bbox_hint":
        assert any("model_box_hint" in w for w in foods["F1"]["warnings"])
    assert c.get(f"/api/v1/meals/{sid}").json()["items"] == []          # nothing written before confirmation
    assert c.get(f"/api/v1/meals/{sid}/recognitions").json()["items"][0]["status"] == "ok"


def test_on_device_failure_without_server_ai_falls_back_to_manual(api):
    c = api()
    sid, up, _, _ = _meal(c)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "on_device_vlm", "device_status": "IMAGE_UNSUPPORTED"}).json()
    assert r["recognition_source"] == "manual" and r["ai_mode"] == "AI_OFF_MANUAL" and r["status"] == "image_unsupported"
    assert [a["status"] for a in r["attempts"]] == ["image_unsupported", "disabled"]
    assert r["foods"] == [] and len(r["unlabeled_regions"]) == len(up["detected_regions"])
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "on_device_vlm", "raw_text": "Sorry, I can't help."}).json()
    assert r["status"] == "refused" and r["recognition_source"] == "manual"


def test_on_device_failure_falls_back_to_server_provider_marked_demo(api):
    c = api(food_vision_provider="mock", food_vision_mock_json=json.dumps(REPLY, ensure_ascii=False))
    assert c.get("/api/v1/meals/vision-capabilities").json()["ai_server"] == "ON"
    sid, _, _, _ = _meal(c)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "on_device_vlm", "device_status": "TIMEOUT",
                                                             "latency_ms": 30000}).json()
    assert r["recognition_source"] == "demo" and r["is_demo"] and r["ai_mode"] == "AI_DEMO"
    assert [a["source"] for a in r["attempts"]] == ["on_device_vlm", "demo"] and len(r["foods"]) == 5
    r2 = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "on_device_vlm", "device_status": "TIMEOUT",
                                                              "fallback_external": False}).json()
    assert r2["recognition_source"] == "manual"


def test_server_provider_errors_are_classified(api):
    c = api(food_vision_provider="anthropic", food_vision_api_key="k", food_vision_api_url="http://127.0.0.1:9/v1",
            food_vision_timeout_seconds=2)
    sid, _, _, _ = _meal(c)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "external_vlm"}).json()
    assert r["recognition_source"] == "manual" and r["status"] in ("provider_error", "timeout")
    assert r["attempts"][0]["error"]


def test_slow_provider_times_out(api, monkeypatch):
    import socket

    def slow(*a, **k):
        raise socket.timeout("timed out")

    monkeypatch.setattr(fv.urllib.request, "urlopen", slow)
    c = api(food_vision_provider="openai_compatible", food_vision_api_key="k", food_vision_api_url="https://x.invalid/v1")
    sid, _, _, _ = _meal(c)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "auto"}).json()
    assert r["status"] == "timeout" and r["recognition_source"] == "manual"


def test_openai_compatible_and_anthropic_payloads(monkeypatch, tmp_path):
    seen = []

    class Resp:
        def __init__(self, body):
            self.body = body

        def read(self):
            return json.dumps(self.body).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout):
        seen.append((req.full_url, dict(req.headers), json.loads(req.data)))
        if "anthropic" in req.full_url:
            return Resp({"content": [{"type": "text", "text": '{"foods":[{"label_ko":"쌀밥"}]}'}]})
        return Resp({"choices": [{"message": {"content": '{"foods":[{"label_ko":"김치"}]}'}}]})

    monkeypatch.setattr(fv.urllib.request, "urlopen", fake)
    b, _, _ = render_meal(seed=7)
    s = _settings(tmp_path, food_vision_provider="openai_compatible", food_vision_api_key="sk", food_vision_api_url="https://h/v1/chat/completions")
    out = fv.recognize_external(None, s, encode_jpeg(b))
    assert out["status"] == "ok" and "김치" in out["text"]
    url, headers, body = seen[-1]
    parts = body["messages"][0]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,") and headers["Authorization"] == "Bearer sk"
    s = _settings(tmp_path, food_vision_provider="anthropic", food_vision_api_key="ak")
    out = fv.recognize_external(None, s, encode_jpeg(b))
    assert out["status"] == "ok" and seen[-1][0] == "https://api.anthropic.com/v1/messages"
    assert seen[-1][2]["messages"][0]["content"][0]["source"]["media_type"] == "image/jpeg"


def test_http_errors_map_to_statuses():
    import io
    import urllib.error

    def err(code, body):
        return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(body.encode()))

    assert fv._classify_http(err(400, '{"error":"model does not support image input"}')) == "image_unsupported"
    assert fv._classify_http(err(401, "bad key")) == "auth_failed"  # pre-merge review MEAL-01: own status
    assert fv._classify_http(err(400, "bad request")) == "prompt_error"
    assert fv._classify_http(err(500, "")) == "provider_error"


def test_settings_validation(tmp_path):
    with pytest.raises(RuntimeError):
        _settings(tmp_path, food_vision_provider="gpt")
    with pytest.raises(RuntimeError):
        _settings(tmp_path, food_vision_provider="openai_compatible", food_vision_api_key="k")
    assert fv.status(_settings(tmp_path, food_vision_provider="anthropic"))["available"] is False  # no key


def test_recognize_requires_before_photo_and_session(api):
    c = api()
    sid, _, _, _ = _meal(c, before=False)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "on_device_vlm", "raw_text": "[]"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "BEFORE_PHOTO_REQUIRED"
    assert c.post("/api/v1/meals/nope/recognize-foods", json={}).status_code == 404
    assert c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "x"}).status_code == 422


# ------------------------------------------------------------------ E2E: photo -> AI candidates -> confirm -> ratio
def test_e2e_ai_candidates_confirm_analyze_and_diary(api):
    c = api()
    sid, up, after, truth = _meal(c)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={
        "source": "on_device_vlm", "raw_text": json.dumps(REPLY, ensure_ascii=False)}).json()
    foods = {f["temp_id"]: f for f in r["foods"]}
    # HUD: keep F2 (kimchi, 100 g typed by the wearer), change F3 to its alternative 삶은달걀, exclude F1/F4/F6
    items = [
        {"label": "배추김치", "nutrition_ref_id": foods["F2"]["nutrition"]["exact_ref_id"], "before_region": foods["F2"]["region"],
         "initial_serving_grams": 100, "serving_source": "user", "recognition_source": "on_device_vlm",
         "ai_label": "배추김치", "region_source": foods["F2"]["region_source"], "recognition_id": r["recognition_id"]},
        {"label": "삶은달걀", "before_region": foods["F3"]["region"], "recognition_source": "on_device_vlm",
         "ai_label": "계란후라이", "region_source": foods["F3"]["region_source"]},
    ]
    assert c.post(f"/api/v1/meals/{sid}/items", json={"items": items}).status_code == 200
    c.post(f"/api/v1/meals/{sid}/photos/after", files={"file": ("a.jpg", after, "image/jpeg")})
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={}).json()
    # the egg is completely gone in the synthetic after photo: never 100 % on its own
    assert res["foods"][1]["unknown_reason"] == "after_food_mask_not_detected"
    assert res["foods"][1]["needs_user_confirmation"] == "all_eaten"
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={"confirmed_all_eaten": [1]}).json()   # the wearer confirms
    k, e = res["foods"]
    assert k["food_name"] == "배추김치" and k["recognition_source"] == "on_device_vlm" and k["ai_label"] == "배추김치"
    assert k["region_source"] == "opencv_detected_via_vlm_bbox" and k["before_area"] > 0
    assert abs(k["estimated_consumed_ratio"] - truth["김치"]["eaten_ratio"]) < 0.12
    assert k["kcal"] is not None and k["unknown_reason"] is None and k["is_demo"] is False
    assert e["ai_label"] == "계란후라이" and e["estimated_consumed_grams"] is None
    assert e["estimated_consumed_ratio"] == 1.0 and e["all_eaten_confirmed"] is True
    assert e["unknown_reason"] == "initial_serving_grams_unknown" and e["kcal"] is None  # no grams invented
    first = c.post(f"/api/v1/meal-logs/from-session/{sid}", json={"meal_type": "lunch", "confirmed": True})
    again = c.post(f"/api/v1/meal-logs/from-session/{sid}", json={"meal_type": "lunch", "confirmed": True})
    assert first.status_code in (200, 201), first.text
    assert again.json()["log"]["id"] == first.json()["log"]["id"]  # existing idempotency kept


def test_liquid_food_ratio_withheld_and_overlap_warned(api):
    c = api()
    sid, up, after, truth = _meal(c)
    box = truth["김치"]["bbox"]
    items = [{"label": "미역국", "before_region": box}, {"label": "배추김치", "before_region": box}]
    c.post(f"/api/v1/meals/{sid}/items", json={"items": items})
    c.post(f"/api/v1/meals/{sid}/photos/after", files={"file": ("a.jpg", after, "image/jpeg")})
    soup, kimchi = c.post(f"/api/v1/meals/{sid}/analyze", json={}).json()["foods"]
    assert soup["liquid_food"] and soup["estimated_consumed_ratio"] is None
    assert soup["unknown_reason"] == "liquid_food_area_not_reliable" and soup["before_area"] is not None
    assert any(w.startswith("region_overlaps_with:배추김치") for w in soup["warnings"])
    assert any(w.startswith("region_overlaps_with:미역국") for w in kimchi["warnings"])
    assert kimchi["estimated_consumed_ratio"] is not None  # counted separately, never merged
    assert soup["recognition_source"] == "manual"


def test_demo_labels_are_marked_demo_in_results(api):
    c = api(food_vision_provider="mock", food_vision_mock_json=json.dumps(REPLY, ensure_ascii=False))
    sid, _, after, _ = _meal(c)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "auto"}).json()
    f2 = next(f for f in r["foods"] if f["temp_id"] == "F2")
    c.post(f"/api/v1/meals/{sid}/items", json={"items": [{"label": "배추김치", "before_region": f2["region"],
                                                          "recognition_source": "demo"}]})
    c.post(f"/api/v1/meals/{sid}/photos/after", files={"file": ("a.jpg", after, "image/jpeg")})
    res = c.post(f"/api/v1/meals/{sid}/analyze", json={}).json()
    assert res["foods"][0]["is_demo"] and res["is_demo"]


def test_privacy_issue_becomes_warning(api):
    c = api()
    sid, _, _, _ = _meal(c)
    r = c.post(f"/api/v1/meals/{sid}/recognize-foods", json={"source": "on_device_vlm", "raw_text":
               '{"foods":[{"label_ko":"쌀밥"}],"image_issues":["person_visible"]}'}).json()
    assert any(w.startswith("privacy:") for w in r["warnings"])


def test_migration_v3_to_v4_keeps_meal_rows(tmp_path):
    from backend.app import models
    from backend.app.db import connect, init_db

    db = tmp_path / "m.sqlite3"
    conn = connect(db)
    init_db(conn)
    conn.execute("INSERT INTO meal_sessions(id, status, created_at, updated_at) VALUES ('s1','created','t','t')")
    conn.execute("INSERT INTO meal_items(id, session_id, position, label, created_at) VALUES ('i1','s1',0,'밥','t')")
    conn.close()
    conn = connect(db)
    init_db(conn)  # idempotent re-run
    cols = {r[1] for r in conn.execute("PRAGMA table_info(meal_items)").fetchall()}
    assert {"recognition_source", "ai_label", "region_source", "recognition_id"} <= cols
    assert conn.execute("SELECT label FROM meal_items WHERE id='i1'").fetchone()[0] == "밥"
    assert conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == str(models.SCHEMA_VERSION)


def test_deeply_nested_reply_is_invalid_json_not_a_crash():
    """Independent review round 5: a 100k-deep model reply raised RecursionError (HTTP 500)."""
    with pytest.raises(ValueError):
        fv._extract_json("[" * 100000 + "]" * 100000)



@pytest.mark.parametrize("box", [[10 ** 400, 0, 0.1, 0.1], {"x": 10 ** 400, "y": 0, "w": 0.1, "h": 0.1}, ["nan", 0, 0.1, 0.1]])
def test_huge_or_nan_box_is_dropped_not_a_crash(box):
    assert fv._bbox(box) == (None, "bbox_unreadable_dropped")



@pytest.mark.parametrize("box", [[1.0, 0.5, 0.01, 0.1], [0.5, 0.5, 1e-9, 0.2], [0, 0, 4e-5, 0.5]])
def test_box_that_becomes_zero_size_is_dropped(box):
    """Independent review round 6: these came back as w=0 and the glasses' item confirm then failed with 422."""
    assert fv._bbox(box) == (None, "bbox_too_small_dropped")
