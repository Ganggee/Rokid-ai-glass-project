"""RAG-02 (pre-merge review): manuals of different models must never be mixed, even under one product_id."""
from __future__ import annotations

import pytest

from backend.app.db import connect
from backend.app.services import guide_search as gs
from backend.app.services import manual_ingest as mi

from .test_guides import _app, ask, meta

OTHER_MODEL = """<!-- page: 1 -->
DEMO 가상 장치 X100 사용설명서 (X200 변형) — 실제 제품 아님
# 3. 연결
1. 전용 앱 "DEMO Link Pro"를 엽니다.
2. 본체 전원 버튼을 7초간 눌러 보라색 표시등이 깜박이게 합니다.
3. 앱에서 X200을 선택합니다.
"""


def _register(s, text, **kw):
    conn = connect(s.database_path)
    try:
        return mi.register(conn, meta(**kw), text.encode("utf-8"), kw.pop("filename", "extra.md"))
    finally:
        conn.close()


def test_registration_rejects_a_model_that_is_not_the_products_model(tmp_path):
    c, s = _app(tmp_path)
    with pytest.raises(mi.IngestError) as e:
        _register(s, OTHER_MODEL, model="X200", manual_title="DEMO X200 변형", revision_date="2026-06-01")
    assert e.value.code == "MODEL_MISMATCH"
    with pytest.raises(mi.IngestError) as e:
        _register(s, OTHER_MODEL, product_id="UNKNOWN-1", model="Z1", manual_title="?", revision_date="2026-06-01",
                  approval_status="pending", source_kind="text")
    assert e.value.code == "UNKNOWN_PRODUCT"
    # case / spacing differences of the SAME model are fine
    r = _register(s, OTHER_MODEL.replace("X200", "X100"), model=" x100 ", manual_title="DEMO X100 메모", revision_date="2025-01-01")
    assert r["result"] in ("indexed", "duplicate")


def test_legacy_row_of_another_model_is_never_used(tmp_path):
    """A document registered before this check with model X200 under DEMO-X100 must not reach answers."""
    c, s = _app(tmp_path)
    r = _register(s, OTHER_MODEL.replace("X200", "X100"), model="X100", manual_title="DEMO X100 다른 판", revision_date="2027-01-01")
    conn = connect(s.database_path)
    try:
        conn.execute("UPDATE manual_documents SET model = 'X200' WHERE id = ?", (r["document"]["id"],))
        conn.commit()
    finally:
        conn.close()
    with c:
        out = ask(c, "연결 방법 알려줘")
        assert out["answerable"] and all("7초" not in st["body"] and "Pro" not in st["body"] for st in out["steps"])
        assert all(ct["document_id"] != r["document"]["id"] for ct in out["citations"] + out["other_sources"])
        hits = c.post("/api/v1/guides/search", json={"question": "연결 방법", "product_id": "DEMO-X100"}).json()
        assert all(h["document_id"] != r["document"]["id"] for h in hits["hits"])


def test_model_omitted_uses_the_products_own_model(tmp_path):
    c, s = _app(tmp_path)
    with c:
        out = ask(c, "연결 방법 알려줘")
    assert out["answerable"] and out["product"]["model"] == "X100" and "3초간" in " ".join(st["body"] for st in out["steps"])


@pytest.mark.parametrize("q", ["X200 연결 방법 알려줘", "x-200은 어떻게 연결해?"])
def test_question_names_another_model_of_the_selected_product(tmp_path, q):
    c, s = _app(tmp_path)
    with c:
        out = ask(c, q)
    assert out["answerable"] is False and out["reason"] == "model_mismatch" and out["steps"] == []


def test_explicit_model_must_match_the_selected_product(tmp_path):
    c, s = _app(tmp_path)
    with c:
        out = ask(c, "연결 방법 알려줘", model="X200")
        assert out["reason"] == "model_mismatch" and out["steps"] == []
        assert ask(c, "연결 방법 알려줘", model="x100")["answerable"]          # same model, other spelling
        assert ask(c, "CR2032 배터리 교체는?")["reason"] != "model_mismatch"   # a part number is not a model


def test_unapproved_newer_and_inactive_old_versions_are_not_used(tmp_path):
    c, s = _app(tmp_path)
    pend = _register(s, OTHER_MODEL.replace("X200", "X100").replace("7초간", "9초간"), model="X100",
                     manual_title="DEMO 가상 장치 X100 사용설명서", manual_version="2.0", revision_date="2027-06-01",
                     approval_status="pending")
    with c:
        out = ask(c, "연결 방법 알려줘")
        assert all("9초간" not in st["body"] for st in out["steps"]) and out["citations"][0]["version"] == "1.0"
        conn = connect(s.database_path)
        try:
            mi.set_approval(conn, pend["document"]["id"], "rejected")
        finally:
            conn.close()
        assert all("9초간" not in st["body"] for st in ask(c, "연결 방법 알려줘")["steps"])


@pytest.mark.parametrize("pid,q,other", [
    ("DEMO-Y200", "X200 연결 방법 알려줘", "X200"),        # independent review: different letter prefix, no family word
    ("CARESENS-AIR", "하이카디 m350 부착 순서", "M350"),     # another catalog product named
    ("HICARDI-M350", "DEMO X100 연결", "X100"),
    ("DEMO-Y200", "Y2000 연결 방법", "Y2000"),              # round 4: was answered as Y200 (substring)
    ("DEMO-X100", "X1000 연결 방법", "X1000"),
])
def test_other_model_named_in_question_is_detected(pid, q, other):
    assert gs.other_model_in_question(q, gs.by_id(pid)) == other


@pytest.mark.parametrize("pid,q", [("DEMO-X100", "CR2032 배터리 교체"), ("DEMO-Y200", "Y200 연결 방법"),
                                   ("CARESENS-AIR", "케어센스 에어 센서 부착"),
                                   # independent review round 3: codes that are not models
                                   ("DEMO-X100", "X100 오류 E101이 떠요"), ("DEMO-X100", "X100 배터리 CR2032 교체 방법"),
                                   ("HICARDI-M350", "하이카디 M350 IP67 방수"), ("HICARDI-M350", "M350 M3 나사"),
                                   ("CARESENS-AIR", "케어센스 에어 오류 E02"), ("DR-NOON", "닥터눈 LR44 전지 P100 R134 B12 D-30"),
                                   ("DEMO-Y200", "Y200 AB1234 부품"),
                                   ("DEMO-Y200", "Y200 패드 크기 50x100mm"), ("DEMO-Y200", "Y200 SN Y200123 확인")])
def test_own_model_or_part_number_is_not_a_mismatch(pid, q):
    assert gs.other_model_in_question(q, gs.by_id(pid)) is None
