"""Task 2 P1: real-meal evaluation script (run here on SYNTHETIC trays only) and 'not measurable' cases."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from .synthetic_meal import encode_jpeg, render_meal

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import evaluate_real_meals as ev  # noqa: E402

REPLY = {"foods": [
    {"temp_id": "F1", "label_ko": "배추김치", "bbox_normalized": [0.615, 0.256, 0.198, 0.194]},
    {"temp_id": "F2", "label_ko": "계란말이", "alternatives": ["삶은달걀"], "bbox_normalized": [0.205, 0.626, 0.185, 0.194]},
]}


class ApiAdapter:
    def __init__(self, c):
        self.c = c

    def json(self, method, path, payload=None):
        r = self.c.request(method, path, json=payload)
        return r.status_code, r.json()

    def image(self, path, data):
        r = self.c.post(path, content=data, headers={"Content-Type": "image/jpeg"})
        return r.status_code, r.json()


def _dataset(tmp_path, consent_second="no"):
    d = tmp_path / "ds"
    d.mkdir()
    b, a, truth = render_meal(seed=7)
    (d / "S1_b.jpg").write_bytes(encode_jpeg(b))
    (d / "S1_a.jpg").write_bytes(encode_jpeg(a))
    (d / "S2_b.jpg").write_bytes(encode_jpeg(b))
    (d / "S2_a.jpg").write_bytes(encode_jpeg(a))
    k = round(truth["김치"]["eaten_ratio"], 3)
    (d / "annotations.csv").write_text(
        ",".join(ev.FIELDS) + "\n"
        f"S1,S1_b.jpg,S1_a.jpg,yes,배추김치,100,,{k},\n"
        "S1,S1_b.jpg,S1_a.jpg,yes,삶은달걀,,,,\n"
        "S1,S1_b.jpg,S1_a.jpg,yes,미역국,,,,not on the tray\n"
        f"S2,S2_b.jpg,S2_a.jpg,{consent_second},배추김치,,,,\n", encoding="utf-8")
    return d, k


def test_dataset_check_skips_sets_without_consent(tmp_path):
    d, _ = _dataset(tmp_path)
    sets, problems = ev.load_dataset(d)
    assert list(sets) == ["S1"] and any("S2" in p and "consent" in p for p in problems)
    assert ev.main(["--dataset", str(d), "--check"]) == 0
    assert ev.load_dataset(tmp_path)[1][0].endswith("not found")


def test_template_parses():
    t = ROOT / "sample-data" / "real-meal-eval" / "annotations_template.csv"
    header = t.read_text(encoding="utf-8").splitlines()[0].split(",")
    assert tuple(header) == ev.FIELDS


def test_evaluate_against_server_with_mock_provider(tmp_path):
    from fastapi.testclient import TestClient

    from backend.app.config import load_settings
    from backend.app.main import create_app

    from .conftest import AUTH, TOKEN, seed

    d, k = _dataset(tmp_path, consent_second="yes")
    s = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "e.sqlite3",
                      upload_dir=tmp_path / "u", food_vision_provider="mock",
                      food_vision_mock_json=json.dumps(REPLY, ensure_ascii=False))
    seed(s.database_path)
    out = tmp_path / "report.json"
    with TestClient(create_app(s)) as c:
        c.headers.update(AUTH)
        assert ev.main(["--dataset", str(d), "--out", str(out)], client_factory=lambda: ApiAdapter(c)) == 0
        assert c.get("/api/v1/meals/sessions").json()["items"] == []        # server copies deleted
    rep = json.loads(out.read_text(encoding="utf-8"))
    sm = rep["summary"]
    assert sm["sets"] == 2 and sm["candidate_generated_rate"] == 1.0 and sm["auto_to_manual_rate"] == 0.0
    s1 = rep["sets"][0]["foods"]
    assert [f["top1"] for f in s1] == [True, False, False] and [f["top3"] for f in s1] == [True, True, False]
    assert s1[0]["ratio_abs_error"] is not None and s1[0]["ratio_abs_error"] < 0.12
    assert s1[1]["ratio_abs_error"] is None and s1[1]["grams_abs_error"] is None   # no reference -> stays empty
    assert s1[2]["unknown_reason"] == "liquid_food_area_not_reliable"
    assert sm["camera_capture_success_rate"] is None and sm["grams_abs_error"]["n"] == 0


def test_white_rice_on_white_plate_is_missed_by_detection_and_said_so(client):
    b, a, truth = render_meal(seed=7)
    sid = client.post("/api/v1/meals/sessions", json={}).json()["session_id"]
    up = client.post(f"/api/v1/meals/{sid}/photos/before", files={"file": ("b.jpg", encode_jpeg(b), "image/jpeg")}).json()
    rice = truth["밥"]["bbox"]
    cx, cy = rice["x"] + rice["w"] / 2, rice["y"] + rice["h"] / 2
    assert not any(d["region"]["x"] <= cx <= d["region"]["x"] + d["region"]["w"] and
                   d["region"]["y"] <= cy <= d["region"]["y"] + d["region"]["h"] for d in up["detected_regions"])
    client.post(f"/api/v1/meals/{sid}/items", json={"items": [{"label": "쌀밥"}]})  # no region: AI off, nothing linked
    client.post(f"/api/v1/meals/{sid}/photos/after", files={"file": ("a.jpg", encode_jpeg(a), "image/jpeg")})
    f = client.post(f"/api/v1/meals/{sid}/analyze", json={}).json()["foods"][0]
    assert f["estimated_consumed_ratio"] is None and f["unknown_reason"] == "no_region_for_item"


def test_flat_white_food_in_box_is_not_measurable(client, monkeypatch):
    import backend.tests.synthetic_meal as sm

    foods = list(sm.FOODS)
    foods[0] = ("밥", (430, 420), (170, 130), (245, 246, 247), 0, 0.60)  # same colour as the plate, no texture
    monkeypatch.setattr(sm, "FOODS", foods)
    b, a, truth = sm.render_meal(seed=7)
    sid = client.post("/api/v1/meals/sessions", json={}).json()["session_id"]
    client.post(f"/api/v1/meals/{sid}/photos/before", files={"file": ("b.jpg", encode_jpeg(b), "image/jpeg")})
    client.post(f"/api/v1/meals/{sid}/items", json={"items": [{"label": "쌀밥", "before_region": truth["밥"]["bbox"],
                                                              "initial_serving_grams": 200, "serving_source": "user"}]})
    client.post(f"/api/v1/meals/{sid}/photos/after", files={"file": ("a.jpg", encode_jpeg(a), "image/jpeg")})
    f = client.post(f"/api/v1/meals/{sid}/analyze", json={}).json()["foods"][0]
    assert f["estimated_consumed_ratio"] is None and f["kcal"] is None
    assert f["unknown_reason"] == "no_food_detected_in_before_region"


@pytest.mark.parametrize("label", ["미역국", "김치찌개", "흰죽", "국"])
def test_liquid_labels(label):
    from backend.app.services.meal_comparison import is_liquid

    assert is_liquid(label, None)
    assert not is_liquid("배추김치", None) and not is_liquid("쌀밥", {"category": "밥류"})
    assert is_liquid("수프 한그릇", {"category": "국·탕류"})


def test_ml_basis_rows_have_no_per_100g_values(conn):
    """100 mL rows are kept without values (no mL->g conversion), so grams never turn into kcal for them."""
    from backend.app.services import nutrition_lookup

    r = nutrition_lookup.match(conn, "달걀찜")["exact"]
    assert r is not None and r["basis"] == "100ml" and r["kcal_per_100g"] is None
