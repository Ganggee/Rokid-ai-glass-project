"""Task 1 P1-A: QR -> OCR -> Vision candidates, code schemes, OCR languages, feedback. No stage ever changes stock."""
from __future__ import annotations

import glob
import json

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from backend.app.config import load_settings
from backend.app.main import create_app
from backend.app.services import image_recognition, vision_product
from backend.app.services.code_schemes import looks_like_gs1, parse_rdp1

from .conftest import AUTH, TOKEN, seed

SENSOR = "CARE-SENS-AIR-SENSOR"


def png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()


def qr(text: str) -> bytes:
    q = cv2.QRCodeEncoder.create().encode(text)
    q = cv2.resize(q, (q.shape[1] * 8, q.shape[0] * 8), interpolation=cv2.INTER_NEAREST)
    q = cv2.copyMakeBorder(q, 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=255)
    return png(cv2.cvtColor(q, cv2.COLOR_GRAY2BGR))


def blank() -> bytes:
    return png(np.full((240, 320, 3), 128, np.uint8))


def korean_label(text: str) -> bytes | None:
    fonts = sorted(glob.glob("/usr/share/fonts/**/NotoSansCJK-Regular.ttc", recursive=True)
                   + glob.glob("/usr/share/fonts/**/NotoSansCJK*.ttc", recursive=True)
                   + glob.glob("C:/Windows/Fonts/malgun.ttf"))
    if not fonts:
        return None
    img = Image.new("RGB", (1000, 200), "white")
    ImageDraw.Draw(img).text((30, 50), text, fill="black", font=ImageFont.truetype(fonts[0], 72))
    import io

    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def make_client(tmp_path, **overrides):
    from fastapi.testclient import TestClient

    db = tmp_path / "r.sqlite3"
    seed(db)
    settings = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=db,
                             upload_dir=tmp_path / "uploads", **overrides)
    c = TestClient(create_app(settings))
    c.headers.update(AUTH)
    return c


def stock(c, pid=SENSOR):
    return c.get(f"/api/v1/inventory/products/{pid}").json()["stock_qty"]


# ---------------------------------------------------------------- code schemes
def test_rdp1_demo_label_parsing_rules():
    ok = parse_rdp1("RDP1|P=CARE-SENS-AIR-SENSOR|L=DEMO-LOT-A|S=000123|E=2027-12-31")
    assert ok == {"scheme": "RDP1", "is_demo_scheme": True, "product_id": SENSOR, "lot_no": "DEMO-LOT-A",
                  "serial": "000123", "expiration_date": "2027-12-31"}
    for bad in ("RDP1|L=X", "RDP1|P=A|E=31/12/2027", "RDP1|P=A|P=B", "RDP1|P=A|Z=1", "RDP2|P=A", "P=A", "RDP1|P="):
        assert parse_rdp1(bad) is None, bad
    assert looks_like_gs1("(01)08800000000019(17)271231(10)LOTX")
    assert looks_like_gs1("https://id.gs1.org/01/08800000000019")
    assert not looks_like_gs1("CARE-SENS-AIR-SENSOR")


def test_resolve_code_rdp1_lot_mismatch_and_gs1(client):
    r = client.post("/api/v1/inventory/resolve-code", json={"code": "RDP1|P=CARE-SENS-AIR-SENSOR|L=DEMO-LOT-A|S=7"}).json()
    assert r["status"] == "matched" and r["product"]["product_id"] == SENSOR
    assert r["evidence"][0]["serial"] == "7" and "lot_mismatch" not in r["evidence"][0]
    mm = client.post("/api/v1/inventory/resolve-code", json={"code": "RDP1|P=CARE-SENS-AIR-SENSOR|L=OTHER-LOT"}).json()
    assert mm["status"] == "matched" and mm["evidence"][0]["lot_mismatch"] == {"label": "OTHER-LOT", "db": "DEMO-LOT-A"}
    unk = client.post("/api/v1/inventory/resolve-code", json={"code": "RDP1|P=NOPE"}).json()
    assert unk["status"] == "unrecognized" and unk["evidence"][0]["error"] == "unknown product_id"
    gs1 = client.post("/api/v1/inventory/resolve-code", json={"code": "(01)08800000000019(10)LOTX"}).json()
    assert gs1["status"] == "unrecognized" and gs1["evidence"][0]["method"] == "gs1_detected_not_parsed"
    assert stock(client) == 20


def test_rdp1_qr_photo_matches_with_scheme_evidence(client):
    body = client.post("/api/v1/inventory/resolve-image",
                       files={"file": ("q.png", qr("RDP1|P=HICARDI-PATCH|L=DEMO-LOT-C|S=42"), "image/png")}).json()
    assert body["status"] == "matched" and body["product"]["product_id"] == "HICARDI-PATCH"
    assert body["evidence"][0]["scheme"]["serial"] == "42"


# ---------------------------------------------------------------- OCR languages
def test_missing_ocr_language_falls_back_and_is_reported(tmp_path):
    if not image_recognition.ocr_available():
        pytest.skip("Tesseract not installed")
    c = make_client(tmp_path, ocr_lang="zzz+eng")
    img = np.full((220, 1100, 3), 255, np.uint8)
    cv2.putText(img, "HiCardi Patch", (30, 130), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (0, 0, 0), 5, cv2.LINE_AA)
    body = c.post("/api/v1/inventory/resolve-image", files={"file": ("l.png", png(img), "image/png")}).json()
    warn = [e for e in body["evidence"] if e.get("warning") == "ocr_lang_missing"]
    assert warn and warn[0]["missing"] == ["zzz"] and warn[0]["used"] == "eng"
    assert body["status"] == "candidates" and body["candidate_source"] == "ocr"
    caps = c.get("/api/v1/inventory/recognition-capabilities").json()
    assert caps["ocr"]["missing_langs"] == ["zzz"] and caps["order"][-1] == "manual_list"


def test_korean_label_ocr_when_kor_installed(tmp_path):
    if "kor" not in image_recognition.ocr_languages():
        pytest.skip("Tesseract 'kor' language pack not installed")
    label = korean_label("하이카디 패치")
    if label is None:
        pytest.skip("no Korean font to render the test label")
    c = make_client(tmp_path, ocr_lang="kor+eng")
    body = c.post("/api/v1/inventory/resolve-image", files={"file": ("k.png", label, "image/png")}).json()
    assert body["status"] == "candidates", body
    assert body["candidates"][0]["product"]["product_id"] == "HICARDI-PATCH"
    assert body["product"] is None and stock(c, "HICARDI-PATCH") == 15


# ---------------------------------------------------------------- Vision stage
def test_vision_disabled_by_default_then_unrecognized(client):
    body = client.post("/api/v1/inventory/resolve-image", files={"file": ("b.png", blank(), "image/png")}).json()
    assert body["status"] == "unrecognized"
    v = [e for e in body["evidence"] if e["method"] == "vision"][0]
    assert v["provider"] == "none" and v["available"] is False


def test_vision_mock_candidates_are_validated_and_never_matched(tmp_path):
    reply = json.dumps({"candidates": [
        {"product_id": "HICARDI-PATCH", "confidence": "medium", "reason": "white patch box with ECG icon"},
        {"product_id": "NOT-IN-CATALOG", "confidence": "high", "reason": "made up"},
        {"product_id": SENSOR, "confidence": "certain!!", "reason": "x" * 500},
        {"product_id": "HICARDI-PATCH", "confidence": "high", "reason": "duplicate"},
        {"product_id": "CARE-SENS-AIR-APPLICATOR", "confidence": "low", "reason": "round applicator"},
        {"product_id": SENSOR, "confidence": "low", "reason": "4th"},
    ]})
    c = make_client(tmp_path, vision_provider="mock", vision_mock_json="Sure! Here you go: " + reply)
    body = c.post("/api/v1/inventory/resolve-image", files={"file": ("b.png", blank(), "image/png")}).json()
    assert body["status"] == "candidates" and body["candidate_source"] == "vision" and body["product"] is None
    ids = [x["product"]["product_id"] for x in body["candidates"]]
    assert ids == ["HICARDI-PATCH", SENSOR, "CARE-SENS-AIR-APPLICATOR"]  # <=3, unknown dropped, no duplicates
    assert body["candidates"][1]["confidence"] == "low" and len(body["candidates"][1]["reason"]) == 120
    assert [e for e in body["evidence"] if e["method"] == "vision"][0]["ignored_ids"] == ["NOT-IN-CATALOG"]
    assert stock(c) == 20 and stock(c, "HICARDI-PATCH") == 15
    stats = c.get("/api/v1/inventory/recognition-stats").json()["by_kind"]
    assert stats["vision"]["candidates"] == 1


def test_vision_garbage_or_failure_falls_back_to_manual(tmp_path):
    c = make_client(tmp_path, vision_provider="mock", vision_mock_json="I think it is a sensor.")
    body = c.post("/api/v1/inventory/resolve-image", files={"file": ("b.png", blank(), "image/png")}).json()
    assert body["status"] == "unrecognized"
    c2 = make_client(tmp_path / "b", vision_provider="anthropic", vision_api_key="",)
    body2 = c2.post("/api/v1/inventory/resolve-image", files={"file": ("b.png", blank(), "image/png")}).json()
    v2 = [e for e in body2["evidence"] if e["method"] == "vision"][0]
    assert body2["status"] == "unrecognized" and v2["available"] is False
    c3 = make_client(tmp_path / "c", vision_provider="anthropic", vision_api_key="k", vision_api_url="http://127.0.0.1:9/x",
                     vision_timeout_seconds=2)
    body3 = c3.post("/api/v1/inventory/resolve-image", files={"file": ("b.png", blank(), "image/png")}).json()
    v3 = [e for e in body3["evidence"] if e["method"] == "vision"][0]
    assert body3["status"] == "unrecognized" and v3.get("error")
    assert c3.get("/api/v1/inventory/recognition-stats").json()["by_kind"]["vision"]["error"] == 1


def test_parse_reply_handles_non_json(conn):
    assert vision_product.parse_reply(conn, "") == ([], [])
    assert vision_product.parse_reply(conn, "{not json}") == ([], [])
    assert vision_product.parse_reply(conn, '{"candidates": "nope"}') == ([], [])


def test_vision_settings_validated(tmp_path):
    with pytest.raises(RuntimeError):
        load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "x.db",
                      upload_dir=tmp_path / "u", vision_provider="gpt-whatever")


# ---------------------------------------------------------------- feedback
def test_recognition_feedback_counts_by_method(client):
    for m, o in (("vision", "selected"), ("vision", "rejected"), ("ocr", "selected"), ("manual", "manual_fallback")):
        assert client.post("/api/v1/inventory/recognition-feedback", json={"method": m, "outcome": o}).status_code == 201
    stats = client.get("/api/v1/inventory/recognition-stats").json()["by_kind"]
    assert stats["vision"] == {"user_rejected": 1, "user_selected": 1}
    assert stats["manual"] == {"user_manual_fallback": 1}
    assert client.post("/api/v1/inventory/recognition-feedback", json={"method": "x", "outcome": "selected"}).status_code == 422
    assert stock(client) == 20
