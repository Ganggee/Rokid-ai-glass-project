"""RV101 field-test fixes (2026-12-10): registered drug permit lookup with its MFDS source, no symptom-based
medicine/dose advice, broad guide question -> topics the registered document covers, document outline endpoint,
and the Chinese-only voice transcript guard. Guide documents here are synthetic TEST text, not manufacturer text."""
from __future__ import annotations

import pytest

from backend.app.agent.grounding import non_korean_transcript
from backend.app.services import drug_info

from .test_agent import agent, say, stock  # noqa: F401  (fixture + helpers)


# ------------------------------------------------------------------ drug permit info
def test_drug_answer_has_ingredient_and_mfds_source():
    r = drug_info.answer("스티렌정 성분 알려줘")
    assert r["status"] == "ok" and r["drug"]["item_seq"] == "200500248"
    assert "애엽95%에탄올 연조엑스" in r["message"] and "60 밀리그램" in r["message"]
    assert "식약처" in r["message"] and "200500248" in r["message"]


def test_drug_efficacy_and_dosing_refusal():
    assert "위점막 병변" in drug_info.answer("스티렌정 효능 알려줘")["message"]
    r = drug_info.answer("스티렌 몇 알 먹어야 돼")
    assert r["dosing_refused"] and "용법·용량" in r["message"]
    assert drug_info.answer("배 아픈데 무슨 약 먹어")["status"] == "out_of_scope"


def test_drug_api(agent):  # noqa: F811
    c, _, _ = agent()
    items = c.get("/api/v1/drugs").json()["items"]
    assert [d["item_seq"] for d in items] == ["200500248"]
    r = c.get("/api/v1/drugs/lookup", params={"q": "스티렌정 업체"}).json()
    assert r["status"] == "ok" and "동아에스티" in r["message"]
    assert c.get("/api/v1/drugs", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_agent_answers_drug_without_model(agent):  # noqa: F811
    c, mock, _ = agent()
    r = say(c, "스티렌정 성분 알려줘")
    assert r["status"] == "success" and "200500248" in r["message"] and "식약처" in r["message"]
    assert mock.calls == [] if hasattr(mock, "calls") else True
    r = say(c, "머리 아픈데 무슨 약 먹어야 해?")
    assert "범위가 아닙니다" in r["message"]


# ------------------------------------------------------------------ STT guard
@pytest.mark.parametrize("text,bad", [("库存查询", True), ("케어센스 재고", False), ("NW400 8개", False),
                                      ("케어센스 库存", False), ("", False)])
def test_non_korean_transcript(text, bad):
    assert non_korean_transcript(text) is bad


def test_chinese_voice_is_not_acted_on(agent):  # noqa: F811
    c, _, _ = agent()
    before = stock(c)
    r = say(c, "使用一个", input_type="voice")
    assert r["status"] == "error" and r["error"]["code"] == "STT_NON_KOREAN" and stock(c) == before


# ------------------------------------------------------------------ guide scope + outline
TEST_MD = """<!-- page: 46 -->
# 센서 부착 순서

1. 유효기간을 확인합니다.
2. 부착 부위를 닦고 말립니다.

<!-- page: 53 -->
# 센서 연결이 안 될 때 조치

1. 블루투스를 껐다 켭니다.
"""


@pytest.fixture()
def guide_client(tmp_path):
    import sys
    from pathlib import Path

    from fastapi.testclient import TestClient

    from backend.app.config import load_settings
    from backend.app.db import connect
    from backend.app.main import create_app

    from .conftest import AUTH, TOKEN, seed

    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "scripts"))
    import import_manuals

    s = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "g.sqlite3",
                      upload_dir=tmp_path / "u", guide_llm_provider="none")
    seed(s.database_path)
    (tmp_path / "air.md").write_text(TEST_MD, encoding="utf-8")
    (tmp_path / "manifest.csv").write_text(
        "product_id,model,manual_title,version,revision_date,language,source_kind,approval_status,file_path,sha256\n"
        "CARESENS-AIR,CareSens Air,TEST 요약,T-1,2026-10-01,ko,text,approved,air.md,\n", encoding="utf-8")
    conn = connect(s.database_path)
    try:
        import_manuals.import_manifest(conn, tmp_path / "manifest.csv")
    finally:
        conn.close()
    with TestClient(create_app(s)) as c:
        c.headers.update(AUTH)
        yield c


def test_broad_question_returns_scope_overview(guide_client):
    r = guide_client.post("/api/v1/guides/ask", json={"question": "사용법 알려줘", "product_id": "CARESENS-AIR"}).json()
    assert r["reason"] == "scope_overview"
    assert [t["section"] for t in r["topics"]] == ["센서 부착 순서", "센서 연결이 안 될 때 조치"]
    assert "TEST 요약 vT-1" in r["answer"]


def test_specific_question_still_cites_page(guide_client):
    r = guide_client.post("/api/v1/guides/ask", json={"question": "블루투스 연결이 안 돼", "product_id": "CARESENS-AIR"}).json()
    assert r["answerable"] and any(c["page"] == 53 for c in r["citations"])


def test_outline_endpoint(guide_client):
    doc = guide_client.get("/api/v1/guides/manuals?product_id=CARESENS-AIR").json()["items"][0]
    o = guide_client.get(f"/api/v1/guides/manuals/{doc['id']}/outline").json()
    assert o["manual"]["manual_title"] == "TEST 요약" and o["manual"]["manual_version"] == "T-1"
    assert [(x["section"], x["page"]) for x in o["sections"]] == [("센서 부착 순서", 46), ("센서 연결이 안 될 때 조치", 53)]
    assert o["text_pages"] == [46, 53]
