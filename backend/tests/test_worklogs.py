"""Task 4: field voice & photo work log. DEMO data only (virtual places/equipment, generated images)."""
from __future__ import annotations

import csv
import io
import json
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone

import pytest
from PIL import Image

from backend.app.services import worklog_parser as wp

from .conftest import AUTH, TOKEN, seed

DEMO = "케어센스 센서 두 개 부족하고, 내일 보충 필요."


# ------------------------------------------------------------------ parser (no AI)
@pytest.mark.parametrize("text,obs,done,todo,unclear,status", [
    ("케어센스 센서 2개 부족, 내일 보충 필요", ["케어센스 센서 2개 부족"], [], ["내일 보충 필요"], [], "확인 필요"),
    ("케어센스 에어 데모 키트 확인. 센서 두 개 부족하고, 내일 추가 준비 필요.", ["센서 2개 부족"], [], ["내일 추가 준비 필요"], [],
     "확인 필요"),
    ("하이카디 체험 장비 외관 정상, 패치 한 개 교체.", ["하이카디 체험 장비 외관 정상"], [], [], ["패치 1개 교체"], "확인 필요"),
    ("하이카디 패치 두 개 교체했음. 외관 이상 없음", ["외관 이상 없음"], ["하이카디 패치 2개 교체"], [], [], "조치 완료"),
    ("장비 외관 정상", ["장비 외관 정상"], [], [], [], "정상"),
    ("배너 파손 그리고 새 배너 주문 예정", ["배너 파손"], [], ["새 배너 주문 예정"], [], "확인 필요"),
])
def test_rules_keep_observed_done_and_planned_apart(text, obs, done, todo, unclear, status):
    r = wp.structure(text, today=date(2026, 11, 28), work_date="2026-11-28", mark_done=True)
    assert (r["observations"], r["actions_completed"], r["follow_up_actions"], r["actions_unclear"]) == (obs, done, todo, unclear)
    assert r["status"] == status and r["structure_source"] == "rules"


def test_rules_never_invent_place_person_or_completion():
    r = wp.structure("케어센스 에어 데모 키트 확인. 센서 두 개 부족하고, 내일 추가 준비 필요.", today=date(2026, 11, 28),
                     work_date="2026-11-28")
    assert r["work_type"] == "데모 키트 구성품 점검" and r["product_candidates"] == ["케어센스 에어"]
    assert r["location"] is None and r["assignee"] is None and {"장소", "담당자"} <= set(r["uncertain_fields"])
    assert r["actions_completed"] == [] and "센서 2개 부족" in r["summary"]
    assert all(n in "2" for n in "".join(c for c in r["summary"] if c.isdigit()))  # only numbers that were said
    r = wp.structure("패치 교체", today=date(2026, 11, 28), work_date="2026-11-28")
    assert r["actions_completed"] == [] and "조치 완료 여부" in r["uncertain_fields"]


def test_rules_date_and_numbers():
    r = wp.structure("어제 전시회 부스 운영. 리플렛 열두 장 부족", today=date(2026, 11, 28), work_date="2026-11-28")
    assert r["work_date"] == "2026-11-27" and r["work_date_source"] == "transcript" and "리플렛 12장 부족" in r["observations"]
    r = wp.structure("11월 20일 방문", today=date(2026, 11, 28), work_date="2026-11-28")
    assert r["work_date"] == "2026-11-20"
    r = wp.structure("어제 방문", today=date(2026, 11, 28), work_date="2026-11-25", work_date_source="user")
    assert r["work_date"] == "2026-11-25"  # the person's own date wins
    assert wp.normalize_numbers("세트 두 개, 두부 한 모") == "세트 2개, 두부 한 모"


# ------------------------------------------------------------------ API helpers
def _app(tmp_path, **kw):
    from fastapi.testclient import TestClient

    from backend.app.config import load_settings
    from backend.app.main import create_app

    s = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "w.sqlite3",
                      upload_dir=tmp_path / "u", **kw)
    if not s.database_path.exists():
        seed(s.database_path)
    c = TestClient(create_app(s))
    c.headers.update(AUTH)
    return c, s


@pytest.fixture()
def api(tmp_path):
    made = []

    def make(**kw):
        c, s = _app(tmp_path, **kw)
        c.__enter__()
        made.append(c)
        return c, s

    yield make
    for c in made:
        c.__exit__(None, None, None)


def jpeg(color=(30, 120, 200), size=(320, 240), exif_gps=False) -> bytes:
    img = Image.new("RGB", size, color)
    out = io.BytesIO()
    if exif_gps:
        ex = Image.Exif()
        ex[0x010F] = "DemoCam"          # Make
        ex[0x8825] = {1: "N", 2: (37.0, 33.0, 0.0), 3: "E", 4: (126.0, 58.0, 0.0)}  # GPS IFD
        img.save(out, "JPEG", exif=ex.tobytes())
    else:
        img.save(out, "JPEG")
    return out.getvalue()


def draft(c, **kw):
    r = c.post("/api/v1/worklogs", json=kw)
    assert r.status_code == 201, r.text
    return r.json()


def say(c, wid, text=DEMO, method="device_stt", edited=None):
    r = c.post(f"/api/v1/worklogs/{wid}/transcribe-text", json={"raw_transcript": text, "edited_transcript": edited,
                                                                "transcription_method": method})
    assert r.status_code == 200, r.text
    return r.json()


def preview(c, wid, **kw):
    r = c.post(f"/api/v1/worklogs/{wid}/structure", json=kw)
    assert r.status_code == 200, r.text
    return r.json()["preview"]


def confirm(c, wid, structured, key=None):
    return c.post(f"/api/v1/worklogs/{wid}/confirm", json={"idempotency_key": key or "wl-" + uuid.uuid4().hex,
                                                           "confirmed": True, "structured": structured})


def confirmed(c, s=None):
    return c.get("/api/v1/worklogs").json()["count"]


# ------------------------------------------------------------------ photos
def test_photo_upload_rules(api, tmp_path):
    c, s = api(worklog_max_photo_bytes=200_000)
    w = draft(c)["id"]
    r = c.post(f"/api/v1/worklogs/{w}/photos?captured_at=2026-11-28T09:10:00%2B09:00",
               files={"file": ("a.jpg", jpeg(exif_gps=True), "image/jpeg")})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["metadata_removed"] and p["captured_at"] == "2026-11-28T09:10:00+09:00" and p["uploaded_at"]
    stored = c.get(p["url"])
    assert stored.status_code == 200
    with Image.open(io.BytesIO(stored.content)) as im:
        assert not im.getexif()  # EXIF incl. GPS gone
    assert (s.upload_dir / "worklogs" / w).is_dir() and not (s.upload_dir / "meals").exists()  # separate from meals
    again = c.post(f"/api/v1/worklogs/{w}/photos", files={"file": ("a.jpg", jpeg(exif_gps=True), "image/jpeg")})
    assert again.status_code == 201 and again.json()["duplicate"] and again.json()["photo_id"] == p["photo_id"]
    png = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 10, 10)).save(png, "PNG")
    assert c.post(f"/api/v1/worklogs/{w}/photos", content=png.getvalue(), headers={"Content-Type": "image/png"}).status_code == 201
    webp = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 200, 10)).save(webp, "WEBP")
    assert c.post(f"/api/v1/worklogs/{w}/photos", content=webp.getvalue(), headers={"Content-Type": "image/webp"}).status_code == 201
    over = c.post(f"/api/v1/worklogs/{w}/photos", files={"file": ("d.jpg", jpeg((1, 2, 3)), "image/jpeg")})
    assert over.status_code == 409 and over.json()["error"]["code"] == "TOO_MANY_PHOTOS"
    bad = c.post(f"/api/v1/worklogs/{w}/photos", files={"file": ("x.jpg", b"not an image", "image/jpeg")})
    assert bad.status_code == 415
    big = c.post(f"/api/v1/worklogs/{w}/photos", content=b"\xff" * 300_000, headers={"Content-Type": "image/jpeg"})
    assert big.status_code == 413
    assert c.get(p["url"], headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get(f"/api/v1/worklogs/{w}").json()["photo_count"] == 3


# ------------------------------------------------------------------ draft / confirm
def test_cancel_leaves_no_record_confirm_once_despite_retries(api):
    c, s = api()
    w = draft(c, client_draft_id="client-aaaa-1")
    assert draft(c, client_draft_id="client-aaaa-1")["id"] == w["id"]   # retry -> same draft
    say(c, w["id"])
    pv = preview(c, w["id"])
    assert confirmed(c) == 0                                             # preview is not a record
    c.request("DELETE", f"/api/v1/worklogs/{w['id']}", json={"confirmed": True})   # cancel = drop the draft
    assert confirmed(c) == 0 and c.get(f"/api/v1/worklogs/{w['id']}").status_code == 404

    w2 = draft(c)["id"]
    say(c, w2)
    pv = preview(c, w2)
    key = "wl-" + uuid.uuid4().hex
    first = confirm(c, w2, pv, key)
    assert first.status_code == 200 and first.json()["status"] == "confirmed" and first.json()["version"] == 1
    for _ in range(3):                                                    # double tap / lost response
        again = confirm(c, w2, pv, key)
        assert again.status_code == 200 and again.json()["replayed"]
    other = confirm(c, w2, pv)
    assert other.status_code == 409 and other.json()["error"]["code"] == "WORKLOG_ALREADY_CONFIRMED"
    changed = confirm(c, w2, {**pv, "summary": "다른 내용"}, key)
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert confirmed(c) == 1
    assert c.post(f"/api/v1/worklogs/{w2}/photos", files={"file": ("a.jpg", jpeg(), "image/jpeg")}).status_code == 409


def test_validation(api):
    c, s = api()
    w = draft(c)["id"]
    assert c.post(f"/api/v1/worklogs/{w}/transcribe-text", json={"raw_transcript": "  ", "transcription_method": "typed_hud"}).status_code == 422
    assert c.post(f"/api/v1/worklogs/{w}/structure", json={}).json()["error"]["code"] == "TRANSCRIPT_REQUIRED"
    future = (date.today() + timedelta(days=5)).isoformat()
    assert c.post("/api/v1/worklogs", json={"work_date": future}).status_code == 422
    assert c.post("/api/v1/worklogs", json={"work_date": "2026-02-30"}).status_code == 422
    assert c.post("/api/v1/worklogs", json={"gps": "37.5,127.0"}).status_code == 422          # unknown fields refused
    assert c.post(f"/api/v1/worklogs/{w}/transcribe-text", json={"raw_transcript": "가" * 2001,
                                                                 "transcription_method": "typed_hud"}).status_code == 422
    say(c, w)
    pv = preview(c, w)
    assert confirm(c, w, {**pv, "observations": ["x" * 201]}).status_code == 422
    assert confirm(c, w, {**pv, "status": "완벽"}).status_code == 422
    assert c.post(f"/api/v1/worklogs/{w}/confirm", json={"idempotency_key": "k" * 10, "confirmed": False,
                                                         "structured": pv}).json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    w2 = draft(c)["id"]
    assert confirm(c, w2, pv).json()["error"]["code"] == "TRANSCRIPT_REQUIRED"  # no text -> no record


def test_text_only_and_no_photo_record(api):
    c, s = api()
    w = draft(c, location_text="DEMO 전시장 B홀", assignee_text="tester-1", products_text="하이카디")["id"]
    say(c, w, "하이카디 체험 장비 외관 정상", method="typed_hud")
    pv = preview(c, w)
    assert pv["location"] == "DEMO 전시장 B홀" and pv["assignee"] == "tester-1" and "장소" not in pv["uncertain_fields"]
    assert pv["photo_ids"] == [] and pv["status"] == "정상"
    r = confirm(c, w, pv).json()
    assert r["photo_count"] == 0 and r["transcription_method"] == "typed_hud"


def test_raw_and_edited_transcript_kept_apart(api):
    c, s = api()
    w = draft(c)["id"]
    say(c, w, "케어센스 센서 두 개 부족", edited="케어센스 센서 세 개 부족")
    pv = preview(c, w)
    assert pv["observations"] == ["케어센스 센서 3개 부족"]                 # structured from the corrected text
    d = c.get(f"/api/v1/worklogs/{w}").json()
    assert d["raw_transcript"] == "케어센스 센서 두 개 부족" and d["edited_transcript"] == "케어센스 센서 세 개 부족"


# ------------------------------------------------------------------ persistence, edit history, delete, retention
def test_restart_patch_history_delete(tmp_path):
    c, s = _app(tmp_path)
    with c:
        w = draft(c)["id"]
        c.post(f"/api/v1/worklogs/{w}/photos", files={"file": ("a.jpg", jpeg(), "image/jpeg")})
        say(c, w)
        confirm(c, w, preview(c, w))
    c2, _ = _app(tmp_path)                                                # server restart, same DB
    with c2:
        d = c2.get(f"/api/v1/worklogs/{w}").json()
        assert d["status"] == "confirmed" and d["photo_count"] == 1 and d["structured"]["observations"] == ["케어센스 센서 2개 부족"]
        p = c2.patch(f"/api/v1/worklogs/{w}", json={"base_version": 1, "confirmed": True, "note": "보충 완료",
                                                    "changes": {"actions_completed": ["센서 2개 보충"], "follow_up_actions": []}})
        assert p.status_code == 200 and p.json()["version"] == 2 and p.json()["structure_source"] == "user_edited"
        stale = c2.patch(f"/api/v1/worklogs/{w}", json={"base_version": 1, "confirmed": True, "changes": {"summary": "x"}})
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "VERSION_CONFLICT"
        revs = c2.get(f"/api/v1/worklogs/{w}/revisions").json()["items"]
        assert [r["kind"] for r in revs] == ["confirm", "patch"]
        assert revs[1]["before"]["follow_up_actions"] == ["내일 보충 필요"] and revs[1]["note"] == "보충 완료"
        pid = d["photos"][0]["photo_id"]
        assert c2.request("DELETE", f"/api/v1/worklogs/{w}/photos/{pid}", json={}).status_code == 400
        assert c2.request("DELETE", f"/api/v1/worklogs/{w}/photos/{pid}", json={"confirmed": True, "reason": "얼굴 보임"}).status_code == 200
        assert c2.get(f"/api/v1/worklogs/{w}").json()["version"] == 3
        assert c2.request("DELETE", f"/api/v1/worklogs/{w}", json={"confirmed": False}).status_code == 400
        gone = c2.request("DELETE", f"/api/v1/worklogs/{w}", json={"confirmed": True, "reason": "test"}).json()
        assert gone["deleted"] == "soft_deleted" and c2.get(f"/api/v1/worklogs/{w}").status_code == 404
        assert c2.get("/api/v1/worklogs?status=deleted").json()["count"] == 1


def test_retention_purge(api):
    from backend.app.db import connect
    from backend.app.services import worklog_service as svc

    c, s = api()
    d = draft(c)["id"]
    c.post(f"/api/v1/worklogs/{d}/photos", files={"file": ("a.jpg", jpeg(), "image/jpeg")})
    keep = draft(c)["id"]
    c.post(f"/api/v1/worklogs/{keep}/photos", files={"file": ("b.jpg", jpeg((9, 9, 9)), "image/jpeg")})
    say(c, keep)
    confirm(c, keep, preview(c, keep))
    conn = connect(s.database_path)
    try:
        later = datetime.now(timezone.utc) + timedelta(days=s.worklog_photo_retention_days + 1)
        dry = svc.purge(conn, s, dry_run=True, now=later)
        assert dry["expired_drafts"] == 1 and dry["photos_purged"] == 2
        svc.purge(conn, s, now=later)
    finally:
        conn.close()
    assert c.get(f"/api/v1/worklogs/{d}").status_code == 404 and not (s.upload_dir / "worklogs" / d).exists()
    kept = c.get(f"/api/v1/worklogs/{keep}").json()
    assert kept["status"] == "confirmed" and kept["photos"][0]["available"] is False and kept["photos"][0]["purged_at"]
    assert c.post("/api/v1/worklogs/purge?dry_run=true").json()["dry_run"] is True


# ------------------------------------------------------------------ search / export
def _two_logs(c):
    w = draft(c, work_date="2026-11-20")["id"]
    say(c, w, "=HYPERLINK(\"http://evil\",\"x\") 하이카디 체험 장비 외관 정상")
    confirm(c, w, preview(c, w))
    w2 = draft(c)["id"]
    c.post(f"/api/v1/worklogs/{w2}/photos", files={"file": ("a.jpg", jpeg(), "image/jpeg")})
    say(c, w2)
    confirm(c, w2, preview(c, w2))
    return w, w2


def test_search_filters(api):
    c, s = api()
    w, w2 = _two_logs(c)
    assert [x["id"] for x in c.get("/api/v1/worklogs?date_to=2026-11-20").json()["items"]] == [w]
    assert [x["id"] for x in c.get("/api/v1/worklogs?product=케어센스").json()["items"]] == [w2]
    assert c.get("/api/v1/worklogs?work_type=장비 점검").json()["count"] == 1
    assert c.get("/api/v1/worklogs?q=보충").json()["items"][0]["id"] == w2


def test_exports_korean_and_formula_safe(api):
    c, s = api()
    w, w2 = _two_logs(c)
    r = c.get("/api/v1/worklogs/export?format=csv")
    assert r.status_code == 200 and r.content.startswith(b"\xef\xbb\xbf") and "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][:3] == ["기록 ID", "작업일", "상태"] and len(rows) == 3
    raw_col = rows[0].index("음성 원문")
    evil = next(x for x in rows[1:] if x[0] == w)
    assert evil[raw_col].startswith("'=HYPERLINK")                         # shown as text, never evaluated
    assert any("케어센스 센서 2개 부족" in cell for cell in rows[1] + rows[2])
    x = c.get("/api/v1/worklogs/export?format=xlsx")
    from openpyxl import load_workbook

    ws = load_workbook(io.BytesIO(x.content))["worklogs"]
    cells = [c2 for row in ws.iter_rows(min_row=2) for c2 in row]
    assert all(cl.data_type != "f" for cl in cells) and any(str(cl.value).startswith("'=HYPERLINK") for cl in cells)
    z = zipfile.ZipFile(io.BytesIO(c.get("/api/v1/worklogs/export?format=zip").content))
    names = z.namelist()
    assert "worklogs.csv" in names and "worklogs.xlsx" in names and any(n.startswith(f"photos/{w2}/") for n in names)
    nz = zipfile.ZipFile(io.BytesIO(c.get("/api/v1/worklogs/export?format=zip&include_photos=false").content))
    assert not any(n.startswith("photos/") for n in nz.namelist())
    assert c.get("/api/v1/worklogs/export?format=docx").status_code == 422
    assert c.get("/api/v1/worklogs/export?format=csv", headers={"Authorization": "Bearer x"}).status_code == 401


def test_pdf_export(api):
    pytest.importorskip("reportlab")
    c, s = api()
    _two_logs(c)
    r = c.get("/api/v1/worklogs/export?format=pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")


# ------------------------------------------------------------------ optional AI tidy-up
LLM_OK = {"work_type": "데모 키트 구성품 점검", "product_candidates": ["케어센스", "닥터눈"],
          "observations": ["케어센스 센서 2개 부족", "센서 5개 파손"],                 # 2nd: never said
          "actions_completed": ["센서 보충"],                                       # said as needed tomorrow
          "follow_up_actions": ["내일 보충 필요", "본사 물류팀에 연락"],               # 2nd: never said
          "actions_unclear": [], "summary": "센서 2개가 부족하여 내일 보충이 필요함."}


def test_llm_output_is_grounded_or_dropped(api):
    c, s = api(worklog_llm_provider="mock", worklog_llm_mock_json=json.dumps(LLM_OK, ensure_ascii=False))
    assert c.get("/api/v1/worklogs/capabilities").json()["llm"]["available"]
    w = draft(c)["id"]
    say(c, w)
    pv = preview(c, w, mode="llm")
    assert pv["structure_source"] == "llm:mock" and pv["is_demo"]
    assert pv["observations"] == ["케어센스 센서 2개 부족"]
    assert pv["actions_completed"] == [] and "센서 보충" in pv["follow_up_actions"]   # moved: transcript says '필요'
    assert "본사 물류팀에 연락" not in pv["follow_up_actions"]
    assert pv["product_candidates"] == ["케어센스"]
    assert any(x.startswith("ungrounded_item_dropped:observations") for x in pv["warnings"])
    assert pv["location"] is None and pv["status"] == "확인 필요"
    assert confirm(c, w, pv).status_code == 200


@pytest.mark.parametrize("reply,warning", [
    ("this is not json", "ai_reply_invalid_json"),
    (json.dumps({"observations": ["완전히 다른 이야기 9개"]}, ensure_ascii=False), "ai_reply_had_no_grounded_items"),
    (json.dumps({"observations": "not a list"}), "ai_reply_invalid_json"),
])
def test_llm_failures_fall_back_to_rules(api, reply, warning):
    c, s = api(worklog_llm_provider="mock", worklog_llm_mock_json=reply)
    w = draft(c)["id"]
    say(c, w)
    pv = preview(c, w, mode="auto")
    assert pv["structure_source"] == "rules" and any(x.startswith(warning) for x in pv["warnings"])
    assert pv["observations"] == ["케어센스 센서 2개 부족"]


def test_llm_off_or_unreachable_and_device_llm(api):
    c, s = api()
    w = draft(c)["id"]
    say(c, w)
    pv = preview(c, w, mode="llm")
    assert pv["structure_source"] == "rules" and any(x.startswith("ai_not_used:disabled") for x in pv["warnings"])
    dev = preview(c, w, mode="device_llm", llm_text="```json\n" + json.dumps(
        {"observations": ["센서 2개 부족"], "follow_up_actions": ["내일 보충 필요"]}, ensure_ascii=False) + "\n```")
    assert dev["structure_source"] == "device_llm" and dev["observations"] == ["센서 2개 부족"]
    c2, _ = api(worklog_llm_provider="anthropic", worklog_llm_api_key="k", worklog_llm_api_url="http://127.0.0.1:9/x",
                worklog_llm_timeout_seconds=2)
    w2 = draft(c2)["id"]
    say(c2, w2)
    pv2 = preview(c2, w2, mode="llm")
    assert pv2["structure_source"] == "rules" and any(x.startswith("ai_not_used:") for x in pv2["warnings"])


def test_settings_validation(tmp_path):
    from backend.app.config import load_settings

    with pytest.raises(RuntimeError):
        load_settings(env_file=tmp_path / "n.env", api_token=TOKEN, worklog_llm_provider="gpt")
    with pytest.raises(RuntimeError):
        load_settings(env_file=tmp_path / "n.env", api_token=TOKEN, worklog_max_photos=0)


# ------------------------------------------------------------------ minimum E2E (prompt section 6)
def test_e2e_demo_utterance_photo_confirm_restart_export(tmp_path):
    c, s = _app(tmp_path)
    with c:
        w = draft(c, client_draft_id="glasses-draft-0001")["id"]
        c.post(f"/api/v1/worklogs/{w}/photos", files={"file": ("demo.jpg", jpeg(), "image/jpeg")})
        say(c, w, "케어센스 센서 2개 부족, 내일 보충 필요")
        pv = preview(c, w)
        assert pv["observations"] == ["케어센스 센서 2개 부족"] and pv["follow_up_actions"] == ["내일 보충 필요"]
        assert pv["actions_completed"] == [] and len(pv["photo_ids"]) == 1 and pv["is_demo"]
        assert confirm(c, w, pv, "confirm-key-0001").status_code == 200
        assert confirm(c, w, pv, "confirm-key-0001").json()["replayed"]
    c2, _ = _app(tmp_path)
    with c2:
        items = c2.get("/api/v1/worklogs").json()["items"]
        assert len(items) == 1 and items[0]["id"] == w and items[0]["photo_count"] == 1
        csvb = c2.get("/api/v1/worklogs/export?format=csv").content.decode("utf-8-sig")
        assert "케어센스 센서 2개 부족" in csvb and "내일 보충 필요" in csvb
        assert c2.get("/api/v1/worklogs/export?format=xlsx").status_code == 200


def test_admin_page_has_no_data_and_needs_token_for_everything(api):
    c, s = api()
    w = draft(c)["id"]
    say(c, w)
    confirm(c, w, preview(c, w))
    html = c.get("/admin/worklogs", headers={"Authorization": ""})
    assert html.status_code == 200 and html.headers["cache-control"] == "no-store"
    assert w not in html.text and "케어센스 센서 2개 부족" not in html.text          # no data in the HTML
    assert "sessionStorage" in html.text and "/api/v1/worklogs" in html.text
    for path in ("/api/v1/worklogs", f"/api/v1/worklogs/{w}", "/api/v1/worklogs/export?format=csv"):
        assert c.get(path, headers={"Authorization": ""}).status_code == 401


def test_access_log_keeps_no_bodies(api):
    from backend.app.db import connect

    c, s = api()
    w = draft(c)["id"]
    say(c, w, "비밀 메모 케어센스 센서 2개 부족")
    conn = connect(s.database_path)
    try:
        dump = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM api_logs").fetchall())
    finally:
        conn.close()
    assert "비밀 메모" not in dump and TOKEN not in dump


def test_purge_script_dry_run(tmp_path, monkeypatch, capsys):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import purge_worklogs

    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "p.sqlite3"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "u"))
    assert purge_worklogs.main([]) == 0
    assert '"dry_run": true' in capsys.readouterr().out


# ------------------------------------------------------------------ pre-merge review WORKLOG-02: no inverted facts
# The parametrized rule tests below run with mark_done=True (WORKLOG_RULES_MARK_DONE=true, the opt-in automatic
# marking) so the classifier itself stays tested. The default never marks anything done: see the test right here.
@pytest.mark.parametrize("text", ["센서 3개 교체했음", "패치 부착 완료", "센서 안 연결했음", "오연결했음", "50% 충전했음",
                                  "패치 교체는 했으나 센서 교체 필요"])
def test_default_rules_never_mark_an_action_done(text):
    r = wp.structure(text, today=date(2026, 11, 29), work_date="2026-11-29")
    assert r["actions_completed"] == [] and r["status"] == "확인 필요", r
    assert all(x.replace(" ", "") in text.replace(" ", "") for x in r["actions_unclear"])   # word for word


def test_default_flow_person_marks_done_then_saved_as_done(api):
    c, s = api()
    w = draft(c)["id"]
    say(c, w, "센서 3개 교체했음")
    pv = preview(c, w)
    assert pv["actions_completed"] == [] and pv["actions_unclear"] == ["센서 3개 교체했음"] and pv["status"] == "확인 필요"
    edited = {**pv, "actions_completed": ["센서 3개 교체했음"], "actions_unclear": [], "status": "조치 완료",
              "uncertain_fields": [u for u in pv["uncertain_fields"] if u != "조치 완료 여부"], "structure_source": "user_edited"}
    rec = confirm(c, w, edited).json()
    assert rec["structured"]["actions_completed"] == ["센서 3개 교체했음"] and rec["structured"]["status"] == "조치 완료"


def test_opt_in_automatic_marking_still_available(api):
    c, s = api(worklog_rules_mark_done=True)
    w = draft(c)["id"]
    say(c, w, "센서 3개 교체했음")
    assert preview(c, w)["actions_completed"] == ["센서 3개 교체"]



@pytest.mark.parametrize("text,obs,done,todo", [
    ("패치 교체 안 했음", ["패치 교체 안 했음"], [], []),
    ("패치 교체 못 했음", ["패치 교체 못 했음"], [], []),
    ("패치 교체하지 못했음", ["패치 교체하지 못했음"], [], []),
    ("패치 교체를 아직 안 했다", ["패치 교체를 아직 안 했다"], [], []),
    ("패치 교체 미완료", ["패치 교체 미완료"], [], []),
    ("교체 완료 안 됨", ["교체 완료 안 됨"], [], []),
    ("설치 필요 없음", ["설치 필요 없음"], [], []),
    ("패치 교체는 했으나 센서 교체 필요", [], ["패치 교체는 했으나"], ["센서 교체 필요"]),
    ("패치 교체 필요", [], [], ["패치 교체 필요"]),
    ("센서 3개 교체했음 그리고 2개 교체 필요", [], ["센서 3개 교체"], ["2개 교체 필요"]),
])
def test_not_done_is_never_recorded_as_done(text, obs, done, todo):
    r = wp.structure(text, today=date(2026, 11, 29), work_date="2026-11-29", mark_done=True)
    assert (r["observations"], r["actions_completed"], r["follow_up_actions"]) == (obs, done, todo), r
    if not done:
        assert r["status"] != "조치 완료"
    if obs and obs[0] != "설치 필요 없음":
        assert r["status"] == "확인 필요"


# independent review round 2: more ways of saying "not done" / "not sure it was done"
@pytest.mark.parametrize("text", ["센서 교체 실패했음", "교체 불가했음", "교체는 생략했음", "교체를 깜빡했음", "교체 없이 점검만 했음",
                                  "교체 취소했음", "교체 연기했음", "교체는 고객이 거부했음", "교체하지 말라고 했음",
                                  "교체했다고 들었음", "교체 완료 여부 모름", "교체 완료라고 했는데 아님",
                                  # round 3
                                  "패치 교체를 시도했으나 결국 못 끼웠음", "배터리 교체는 보류했음", "교체할 뻔했음",
                                  "교체했어야 했는데", "교체를 못 끝냈음", "교체했다더라", "교체 완료라던데",
                                  "교체 완료됐을 수도 있음", "교체 완료 여부는 확인 전", "충전 시도했지만 안 됨", "교체 완료(X)"])
def test_failed_skipped_refused_or_hearsay_is_never_done(text):
    r = wp.structure(text, today=date(2026, 11, 29), work_date="2026-11-29", mark_done=True)
    assert r["actions_completed"] == [] and r["status"] == "확인 필요", r
    kept = r["observations"] + r["actions_unclear"]
    flat = text.replace(" ", "")                                               # wording kept, ending included
    assert all(k.replace(" ", "") in flat for k in kept) and sum(len(k.replace(" ", "")) for k in kept) == len(flat), kept


@pytest.mark.parametrize("text,kind", [("이상 없이 정상 작동", "observation"), ("LED 깜빡임 확인", "context"),
                                       ("연기 냄새 없음 정상", "observation"), ("센서 교체했음", "completed")])
def test_not_done_words_do_not_misfire(text, kind):
    assert wp.classify(text) == kind


ROUND4_NOT_DONE = ("부분 교체함, 일부만 교체함, 한 개만 교체함, 교체 반만 함, 교체 거의 다 함, 교체 일부 완료, 교체 절반 완료, 교체했음?, "
                   "교체 완료?, 교체하려고 했음, 교체하려고 함, 교체하기로 함, 교체는 김 대리가 하기로 함, 교체는 다음 담당자가 함, "
                   "교체할지 고민함, 교체했으면 함, 교체하자고 함, 교체 안내함, 교체 권고함, 교체 검토함, 교체 문의함, 교체했는지 확인함, "
                   "교체했나 확인함, 교체 완료 표시만 함, 교체한 걸로 기억함, 교체가 됐는지 봐야 함, 교체를 시작함, 교체 시작했음, "
                   "교체 착수함, 교체 진행함, 교체 승인 대기함").split(", ")


@pytest.mark.parametrize("text", ROUND4_NOT_DONE)
def test_round4_partial_intended_or_other_verb_is_never_done(text):
    """Independent review round 4: 31 phrasings that ended in '함' or a completion word after another verb."""
    r = wp.structure(text, today=date(2026, 11, 29), work_date="2026-11-29", mark_done=True)
    assert r["actions_completed"] == [] and r["status"] == "확인 필요", r


@pytest.mark.parametrize("text", ["센서 미연결됨", "케이블 잘못 연결됨", "패치 미부착됨", "배터리 미충전됨", "프로그램 미설치됨",
                                  "배터리 덜 충전됨", "센서 거꾸로 부착됨", "커넥터 느슨하게 연결됨", "배터리 50%만 충전됨",
                                  "센서 반쯤 교체함", "2개만교체함", "교체 안하고 충전함", "교체 못하고 세척함"])
def test_round5_state_wrong_or_partial_result_is_not_done(text):
    """Independent review round 5: a bare '됨' ending made '센서 미연결됨' a confirmed completed action."""
    r = wp.structure(text, today=date(2026, 11, 29), work_date="2026-11-29", mark_done=True)
    assert r["actions_completed"] == [] and r["status"] == "확인 필요" and r["observations"] == [text], r


def test_round5_mixed_sentence_keeps_the_not_done_part(api):
    c, s = api()
    w = draft(c)["id"]
    say(c, w, "센서는 교체했지만 배터리는 미교체함")
    pv = preview(c, w)
    assert pv["observations"] == ["배터리는 미교체함"] and pv["status"] == "확인 필요"
    rec = confirm(c, w, pv).json()
    assert rec["structured"]["status"] == "확인 필요" and "배터리는 미교체함" in rec["structured"]["observations"]


def test_done_then_fell_out_again_needs_a_check():
    r = wp.structure("센서 교체했지만 다시 빠짐", today=date(2026, 11, 29), work_date="2026-11-29", mark_done=True)
    assert r["status"] == "확인 필요" and "다시 빠짐" in r["observations"], r


@pytest.mark.parametrize("text", ["센서 3개 교체했음", "센서 교체 완료", "고장 없이 교체 완료", "연기 감지기 교체했음", "패치 충전함",
                                  "세척 완료했습니다", "부착 완료됨", "교체하였음", "교체하였습니다", "교체 끝", "교체해 둠",
                                  "교체해놨음"])
def test_plain_completion_is_still_done(text):
    r = wp.structure(text, today=date(2026, 11, 29), work_date="2026-11-29", mark_done=True)
    assert len(r["actions_completed"]) == 1 and r["status"] == "조치 완료", r


def test_unusual_completion_wording_goes_to_unclear_not_done():
    """Known safe-side limit: wording the rules do not recognise is never 'done'; the person moves it with one tap."""
    for text in ("교체 취소 요청 처리 완료", "포기하지 않고 수리 완료", "교체됨"):   # '됨' alone is also a state (round 5)
        r = wp.structure(text, today=date(2026, 11, 29), work_date="2026-11-29", mark_done=True)
        assert r["actions_completed"] == [] and r["status"] == "확인 필요", r


# ------------------------------------------------------------------ pre-merge review WORKLOG-01: attached != analysed
PHOTO_REPLY = {"labels_seen": ["CareSens Air DEMO KIT", "LOT DEMO-01"], "product_names_seen": ["케어센스 에어"],
               "visible_state": ["상자 열림", "센서 교체 완료됨", "고장 원인은 낙하"], "privacy_issue": False}


def _with_photo(c, text=DEMO):
    w = draft(c)["id"]
    c.post(f"/api/v1/worklogs/{w}/photos", files={"file": ("a.jpg", jpeg(), "image/jpeg")})
    if text:
        say(c, w, text)
    return w


def test_voice_only_record(api):
    c, s = api(worklog_vision_provider="mock", worklog_vision_mock_json=json.dumps(PHOTO_REPLY, ensure_ascii=False))
    w = draft(c)["id"]
    say(c, w)
    pv = preview(c, w, analyze_photos=True)
    assert pv["photo_analysis"]["status"] == "no_photos" and pv["visual_observation_candidates"] == []
    assert confirm(c, w, pv).status_code == 200


def test_photo_only_draft_cannot_be_confirmed_but_is_kept(api):
    c, s = api()
    w = _with_photo(c, text=None)
    r = c.post(f"/api/v1/worklogs/{w}/structure", json={"analyze_photos": True})
    assert r.status_code == 422 and r.json()["error"]["code"] == "TRANSCRIPT_REQUIRED"
    assert c.get(f"/api/v1/worklogs/{w}").json()["photo_count"] == 1 and confirmed(c) == 0


def test_photo_attached_but_ai_off_is_labelled_attached_only(api):
    c, s = api()
    w = _with_photo(c)
    pv = preview(c, w)
    assert pv["photo_analysis"] == {"status": "not_requested", "provider": "none", "photos_attached": 1,
                                    "photos_analyzed": 0, "is_demo": False}
    pv2 = preview(c, w, analyze_photos=True)
    assert pv2["photo_analysis"]["status"] == "disabled" and pv2["visual_observation_candidates"] == []
    assert any(x.startswith("photo_ai_off") for x in pv2["warnings"])
    assert pv2["observations"] == ["케어센스 센서 2개 부족"]                 # text log unaffected
    assert c.get("/api/v1/worklogs/capabilities").json()["photo_ai"]["available"] is False


def test_voice_plus_photo_candidates_kept_apart_and_filtered(api):
    c, s = api(worklog_vision_provider="mock", worklog_vision_mock_json=json.dumps(PHOTO_REPLY, ensure_ascii=False))
    w = _with_photo(c)
    pv = preview(c, w, analyze_photos=True)
    vc = pv["visual_observation_candidates"]
    assert pv["photo_analysis"]["status"] == "ok" and pv["photo_analysis"]["photos_analyzed"] == 1 and pv["is_demo"]
    assert "[사진 1] 라벨: CareSens Air DEMO KIT" in vc and "[사진 1] 보이는 상태: 상자 열림" in vc
    assert not any("완료" in x or "원인" in x for x in vc)                    # no completion / cause from a photo
    assert pv["observations"] == ["케어센스 센서 2개 부족"]                    # voice facts unchanged, photo not merged
    r = confirm(c, w, pv)
    assert r.status_code == 200 and r.json()["structured"]["observations"] == ["케어센스 센서 2개 부족"]


def test_photo_voice_mismatch_is_flagged(api):
    reply = {"labels_seen": ["HiCardi DEMO"], "product_names_seen": ["하이카디"], "visible_state": []}
    c, s = api(worklog_vision_provider="mock", worklog_vision_mock_json=json.dumps(reply, ensure_ascii=False))
    w = _with_photo(c)
    pv = preview(c, w, analyze_photos=True)
    assert any(x.startswith("photo_voice_mismatch: photo shows 하이카디, description says 케어센스 에어") for x in pv["warnings"])
    assert pv["product_candidates"] == ["케어센스 에어"]                       # never switched automatically


@pytest.mark.parametrize("reply", ["not json", "[1, 2]"])
def test_photo_analysis_failure_keeps_text_log(api, reply):
    c, s = api(worklog_vision_provider="mock", worklog_vision_mock_json=reply)
    w = _with_photo(c)
    pv = preview(c, w, analyze_photos=True)
    assert pv["photo_analysis"]["status"] == "failed" and pv["visual_observation_candidates"] == []
    assert pv["observations"] == ["케어센스 센서 2개 부족"] and confirm(c, w, pv).status_code == 200


def test_photo_candidate_confirmed_by_the_person_is_saved(api):
    c, s = api(worklog_vision_provider="mock", worklog_vision_mock_json=json.dumps(PHOTO_REPLY, ensure_ascii=False))
    w = _with_photo(c)
    pv = preview(c, w, analyze_photos=True)
    edited = {**pv, "observations": pv["observations"] + ["[사진 1] 보이는 상태: 상자 열림"],
              "visual_observation_candidates": [x for x in pv["visual_observation_candidates"] if "상자 열림" not in x]}
    r = confirm(c, w, edited).json()
    assert "[사진 1] 보이는 상태: 상자 열림" in r["structured"]["observations"]
    assert r["structured"]["visual_observation_candidates"] == []          # unaccepted candidates are not kept


def test_photo_ai_setting_validation(tmp_path):
    from backend.app.config import load_settings

    with pytest.raises(RuntimeError):
        load_settings(env_file=tmp_path / "n.env", api_token=TOKEN, worklog_vision_provider="gpt")


def test_photo_marked_sensitive_is_not_sent(api):
    c, s = api(worklog_vision_provider="mock", worklog_vision_mock_json=json.dumps(PHOTO_REPLY, ensure_ascii=False))
    from backend.app.db import connect

    w = _with_photo(c)
    conn = connect(s.database_path)
    conn.execute("UPDATE worklog_photos SET privacy_flag = 'user_flagged' WHERE worklog_id = ?", (w,))
    conn.commit()
    conn.close()
    pa = preview(c, w, analyze_photos=True)
    assert pa["photo_analysis"]["status"] == "skipped" and pa["photo_analysis"]["photos_analyzed"] == 0
    assert pa["visual_observation_candidates"] == []


def test_model_reported_person_in_photo_gives_no_candidates(api):
    reply = {**PHOTO_REPLY, "privacy_issue": True}
    c, s = api(worklog_vision_provider="mock", worklog_vision_mock_json=json.dumps(reply, ensure_ascii=False))
    w = _with_photo(c)
    pv = preview(c, w, analyze_photos=True)
    assert pv["visual_observation_candidates"] == [] and any("privacy_issue" in x for x in pv["warnings"])


def test_confirm_recomputes_status_and_summary_from_the_lists(api):
    """Independent review round 6: the admin form moved an item to 'done' but kept the preview status / summary."""
    c, s = api()
    w = draft(c)["id"]
    say(c, w, "센서 교체 완료")
    pv = preview(c, w)
    stale = {**pv, "actions_completed": pv["actions_unclear"], "actions_unclear": []}   # status still '확인 필요'
    rec = confirm(c, w, stale).json()["structured"]
    assert rec["status"] == "조치 완료" and "조치 완료 여부" not in rec["uncertain_fields"]
    assert "완료: 센서 교체 완료." in rec["summary"] and "완료 여부 확인 필요" not in rec["summary"]


def test_ai_summary_cannot_claim_done(api):
    reply = {"work_type": "장비 점검", "observations": ["센서 교체 안 했음"], "actions_completed": [], "follow_up_actions": [],
             "actions_unclear": [], "summary": "센서 교체 안 했음 모두 완료함."}
    c, s = api(worklog_llm_provider="mock", worklog_llm_mock_json=json.dumps(reply, ensure_ascii=False))
    w = draft(c)["id"]
    say(c, w, "센서 교체 안 했음")
    pv = preview(c, w, mode="llm")
    assert pv["status"] == "확인 필요" and "완료함" not in pv["summary"], pv["summary"]
