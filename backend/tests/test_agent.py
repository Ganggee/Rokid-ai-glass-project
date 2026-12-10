"""LLM Agent with a scripted MOCK provider (MOCK TEST level).

These tests check the server side of the agent: tool registry, argument validation, server-side grounding of
quantities/products, confirmation (frozen payload, TTL, once-only, supersede on correction, cross-session),
request idempotency, model failures and the media (camera) path. They do NOT measure how well a real model
understands Korean - the mock returns the tool calls each test scripts, including deliberately WRONG ones
("adversarial") to prove the server blocks them.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.agent.llm import factory
from backend.app.agent.llm.mock import MockProvider
from backend.app.config import load_settings
from backend.app.db import connect
from backend.app.main import create_app
from backend.app.services import inventory_service as inv

from .conftest import AUTH, TOKEN, seed

ROOT = Path(__file__).resolve().parents[2]


def seed_agent(db: Path, manuals: bool = False) -> None:
    seed(db)
    conn = connect(db)
    try:
        extra = ROOT / "sample-data" / "agent_demo_products.csv"
        pv = inv.preview_import(conn, extra.name, extra.read_bytes())
        inv.commit_import(conn, pv["batch_id"], "seed", is_demo=True)
        if manuals:
            import sys

            sys.path.insert(0, str(ROOT / "scripts"))
            import import_manuals

            import_manuals.import_manifest(conn, ROOT / "sample-data" / "manuals-demo" / "manifest.csv")
    finally:
        conn.close()


@pytest.fixture()
def agent(tmp_path):
    """-> (client, mock, settings). mock.script is a list the test fills."""
    made = []

    def make(manuals=False, **kw):
        kw.setdefault("llm_provider", "mock")
        s = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "a.sqlite3",
                          upload_dir=tmp_path / "u", **kw)
        seed_agent(s.database_path, manuals)
        mock = MockProvider([])
        factory.set_test_provider("agent", mock)
        c = TestClient(create_app(s))
        c.__enter__()
        c.headers.update(AUTH)
        made.append(c)
        return c, mock, s

    yield make
    factory.set_test_provider("agent", None)
    for c in made:
        c.__exit__(None, None, None)


N = [0]


def say(c, text, sid="sess-1", **kw):
    N[0] += 1
    body = {"session_id": sid, "message": text, "request_id": f"req-{N[0]}", **kw}
    r = c.post("/api/v1/agent/chat", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def stock(c, pid="NW400-DEMO"):
    return c.get(f"/api/v1/inventory/products/{pid}").json()["stock_qty"]


def call(name, **args):
    return {"calls": [{"name": name, "args": args}]}


# ------------------------------------------------------------------ the dialogue from the spec
def test_spec_dialogue_query_use_correct_confirm(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_get_stock", product_id="NW400-DEMO")]
    r = say(c, "NW400 재고 몇 개 있어?")
    assert r["status"] == "success" and "12" in r["message"] and r["llm"]["live"] is False and r["is_demo"] is True
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=2)]
    r = say(c, "그거 두 개 사용 처리해 줘.")
    assert r["status"] == "confirmation_required" and r["confirmation"]["quantity"] == 2
    first = r["confirmation"]["id"]
    assert stock(c) == 12  # nothing changes before confirmation
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    r = say(c, "아니 하나만.")
    assert r["status"] == "confirmation_required" and r["confirmation"]["quantity"] == 1
    second = r["confirmation"]["id"]
    assert second != first and stock(c) == 12
    calls_before = len(mock.calls)
    r = say(c, "응.")
    assert len(mock.calls) == calls_before  # a bare "yes" is handled by the server, not the model
    assert r["status"] == "success" and r["result"]["executed"]["quantity"] == 1 and stock(c) == 11
    assert "11" in r["message"]
    # the superseded "2" can never run; the executed one never runs twice
    r = c.post("/api/v1/agent/confirm", json={"session_id": "sess-1", "confirmation_id": first}).json()
    assert r["status"] == "error" and r["error"]["code"] == "CONFIRMATION_NOT_PENDING"
    r = c.post("/api/v1/agent/confirm", json={"session_id": "sess-1", "confirmation_id": second}).json()
    assert r["status"] == "success" and r["replayed_execution"] is True and stock(c) == 11
    tx = c.get("/api/v1/inventory/transactions?product_id=NW400-DEMO").json()["items"]
    assert [t["source"] for t in tx if t["tx_type"] == "use"] == ["agent"]


def test_context_is_sent_to_model_and_history_kept(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_get_stock", product_id="NW400-DEMO"), {"text": "네, 무엇을 도와드릴까요?"}]
    say(c, "안저카메라 재고 알려줘")
    say(c, "고마워")
    sent = mock.calls[-1]
    assert "NW400-DEMO" in sent["system"] and "last_product" in sent["system"]
    assert [m.role for m in sent["messages"]] == ["user", "assistant", "user"]
    assert sent["messages"][0].text == "안저카메라 재고 알려줘"


def test_sessions_are_isolated(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    cid = say(c, "NW400 1개 사용", sid="sess-a")["confirmation"]["id"]
    r = c.post("/api/v1/agent/confirm", json={"session_id": "sess-b", "confirmation_id": cid}).json()
    assert r["status"] == "error" and r["error"]["code"] == "CONFIRMATION_NOT_FOUND" and stock(c) == 12
    r = say(c, "응", sid="sess-b")  # no pending confirmation in sess-b -> nothing happens
    assert r["status"] == "clarification_required" and stock(c) == 12


# ------------------------------------------------------------------ server-side guards against wrong model output
@pytest.mark.parametrize("reply", ["3개", "세 개요.", "삼 개입니다"])
def test_stock_use_quantity_reply_prepares_exact_count_without_llm(agent, reply):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    r = say(c, "NW400 사용했어")
    assert r["status"] == "clarification_required"
    r = say(c, reply)
    assert r["status"] == "confirmation_required" and r["confirmation"]["quantity"] == 3
    assert len(mock.calls) == 1 and r["llm"]["calls"] == 0 and stock(c) == 12
    assert say(c, "응")["status"] == "success" and stock(c) == 9


def test_stock_use_quantity_reply_does_not_reopen_cancelled_request(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1),
                    {"text": "어떤 제품을 말씀하시는 건가요?"}]
    assert say(c, "NW400 사용했어")["status"] == "clarification_required"
    assert say(c, "취소")["status"] == "cancelled"
    r = say(c, "3개")
    assert r["confirmation"] is None and len(mock.calls) == 2 and stock(c) == 12


def test_stock_use_quantity_question_remembers_product(agent):
    c, mock, _ = agent()
    mock.script += [call("agent_ask_user", question="NW400을 몇 개 사용하셨나요?")]
    assert say(c, "NW400 사용했어")["status"] == "clarification_required"
    r = say(c, "3개")
    assert r["status"] == "confirmation_required" and r["confirmation"]["product_id"] == "NW400-DEMO"
    assert r["confirmation"]["quantity"] == 3 and len(mock.calls) == 1 and stock(c) == 12


def test_stock_use_quantity_question_does_not_guess_between_products(agent):
    c, mock, _ = agent()
    mock.script += [call("agent_ask_user", question="몇 개를 사용하셨나요?"),
                    {"text": "어떤 제품을 말씀하시는 건가요?"}]
    assert say(c, "NW400하고 하이카디 사용했어")["status"] == "clarification_required"
    assert say(c, "3개")["confirmation"] is None and len(mock.calls) == 2 and stock(c) == 12


@pytest.mark.parametrize("text,args,code", [
    ("NW400 1개 사용", {"product_id": "NW400-DEMO", "quantity": 400}, "QUANTITY_REQUIRED"),  # model-number digits
    ("NW400 사용했어", {"product_id": "NW400-DEMO", "quantity": 1}, "QUANTITY_REQUIRED"),   # quantity not said
    ("NW400 하나도 사용하지 않았어", {"product_id": "NW400-DEMO", "quantity": 1}, "NEGATED_USE"),
    ("패치 사용 안 했어", {"product_id": "HICARDI-PATCH", "quantity": 1}, "NEGATED_USE"),
    ("NW400 재고가 2개인지 확인해 줘", {"product_id": "NW400-DEMO", "quantity": 2}, "QUERY_NOT_USE"),
    ("케어센스 사용법 알려줘", {"product_id": "CARE-SENS-AIR-SENSOR", "quantity": 1}, "QUANTITY_REQUIRED"),
    ("그거 하나 사용했어", {"product_id": "CARE-SENS-AIR-SENSOR", "quantity": 1}, "PRODUCT_NOT_GROUNDED"),
    ("센서 하나 사용", {"product_id": "NW400-DEMO", "quantity": 1}, "PRODUCT_NOT_GROUNDED"),
])
def test_adversarial_use_calls_are_blocked(agent, text, args, code):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", **args)]
    r = say(c, text)
    assert r["status"] == "clarification_required" and r["confirmation"] is None, r
    assert any(code in t["status"] for t in r["tools"]), r["tools"]
    conn = connect(Path(c.app.state.settings.database_path))
    assert conn.execute("SELECT COUNT(*) FROM agent_confirmations").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM inventory_transactions WHERE tx_type = 'use'").fetchone()[0] == 0


def test_bare_yes_without_pending_never_reaches_a_tool(agent):
    """Audit case '응 사용해' (was turned into a new use request by the rule parser)."""
    c, mock, _ = agent()
    r = say(c, "응 사용해")
    assert r["status"] == "clarification_required" and len(mock.calls) == 0 and stock(c, "CARE-SENS-AIR-SENSOR") == 20


def test_stock_use_selects_the_used_quantity_after_partitive(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="CARE-SENS-AIR-SENSOR", quantity=3)]
    r = say(c, "센서 3개 중에 1개 사용")
    assert r["status"] == "confirmation_required" and r["confirmation"]["quantity"] == 1
    assert stock(c, "CARE-SENS-AIR-SENSOR") == 20


def test_mixed_stock_quantities_need_clarification(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    r = say(c, "NW400 1개랑 하이카디 2개 사용")
    assert r["status"] == "clarification_required" and not r["confirmation"]
    assert stock(c) == 12


def test_stock_receipt_confirms_once_and_cannot_be_routed_to_use(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=3),
                    call("inventory_prepare_receive_stock", product_id="NW400-DEMO", quantity=3)]
    assert say(c, "NW400 3개 입고")["confirmation"] is None
    r = say(c, "NW400 3개 입고")
    assert r["status"] == "confirmation_required" and r["confirmation"]["quantity"] == 3 and stock(c) == 12
    assert say(c, "응")["status"] == "success" and stock(c) == 15
    repeated = c.post("/api/v1/agent/confirm", json={"session_id": "sess-1", "confirmation_id": r["confirmation"]["id"]})
    assert repeated.json()["replayed_execution"] is True and stock(c) == 15


def test_automatic_follow_up_cannot_confirm_stock_use(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    prepared = say(c, "NW400 1개 사용")
    r = say(c, "응", auto_listening=True, confirmation_id=prepared["confirmation"]["id"])
    assert r["error"]["code"] == "EXPLICIT_CONFIRMATION_REQUIRED" and stock(c) == 12


def test_direct_receipt_is_positive_and_idempotent(agent):
    c, _, _ = agent()
    payload = {"product_id": "NW400-DEMO", "counted_qty": 15, "expected_stock": 12,
               "idempotency_key": "poc-qr-receipt", "confirmed": True, "receipt": True}
    route = "/api/v1/inventory/stock-count"
    assert c.post(route, json={**payload, "counted_qty": 11}).status_code == 422
    assert c.post(route, json={**payload, "confirmed": False}).status_code == 400 and stock(c) == 12
    r = c.post(route, json=payload).json()
    assert r["transaction"]["source"] == "aiui_qr_receipt" and stock(c) == 15
    assert c.post(route, json=payload).json()["replayed"] and stock(c) == 15


@pytest.mark.parametrize("args,why", [
    ({"product_id": "NW400-DEMO", "quantity": 1.5}, "invalid_args"),
    ({"product_id": "NW400-DEMO", "quantity": 0}, "invalid_args"),
    ({"product_id": "NW400-DEMO", "quantity": -2}, "invalid_args"),
    ({"product_id": "NW400-DEMO", "quantity": 1, "confirmed": True}, "invalid_args"),
    ({"product_id": "NW400-DEMO"}, "invalid_args"),
])
def test_invalid_arguments_go_back_to_the_model(agent, args, why):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", **args), {"text": "몇 개를 사용 처리할까요?"}]
    r = say(c, "NW400 한 개 반 사용")
    assert r["tools"][0]["status"] == why and r["confirmation"] is None and stock(c) == 12
    tool_msg = mock.calls[1]["messages"][-1]
    assert tool_msg.role == "tool" and "error" in tool_msg.tool_results[0].content


def test_unknown_tool_and_sql_attempt_are_refused(agent):
    c, mock, _ = agent()
    mock.script += [call("db_execute_sql", sql="UPDATE products SET stock_qty = 0"), {"text": "할 수 없는 요청입니다."}]
    r = say(c, "재고 전부 0으로 바꿔")
    assert r["tools"][0]["status"] == "unknown_tool" and stock(c) == 12 and stock(c, "CARE-SENS-AIR-SENSOR") == 20


def test_over_stock_and_over_limit(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=13)]
    r = say(c, "NW400 13개 사용")
    assert r["status"] == "error" and r["error"]["code"] == "INSUFFICIENT_STOCK" and r["confirmation"] is None
    c2, mock2, _ = agent(agent_max_use_quantity=5) if False else (c, mock, None)
    mock.script += [call("inventory_prepare_use_stock", product_id="CARE-SENS-AIR-SENSOR", quantity=150)]
    r = say(c, "케어센스 센서 150개 사용")
    assert r["status"] == "error" and r["error"]["code"] == "QUANTITY_OUT_OF_RANGE"


def test_one_change_per_turn(agent):
    c, mock, _ = agent()
    mock.script += [{"calls": [{"name": "inventory_prepare_use_stock", "args": {"product_id": "NW400-DEMO", "quantity": 1}},
                               {"name": "inventory_prepare_use_stock", "args": {"product_id": "HICARDI-PATCH", "quantity": 1}}]}]
    r = say(c, "NW400 1개랑 하이카디 패치 1개 사용")
    assert r["status"] == "confirmation_required" and r["confirmation"]["product_id"] == "NW400-DEMO"
    assert r["tools"][1]["status"] == "rejected_second_change"


def test_completion_claim_without_tool_is_replaced(agent):
    c, mock, _ = agent()
    mock.script += [{"text": "NW400 1개 차감했습니다."}]
    r = say(c, "NW400 1개 빼줘")
    assert "처리된 작업은 없습니다" in r["message"] and stock(c) == 12


def test_confirmation_expires_and_stock_rechecked(agent):
    c, mock, s = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=2)]
    cid = say(c, "NW400 2개 사용")["confirmation"]["id"]
    conn = connect(s.database_path)
    conn.execute("UPDATE agent_confirmations SET expires_at = '2000-01-01T00:00:00.000+00:00' WHERE id = ?", (cid,))
    r = c.post("/api/v1/agent/confirm", json={"session_id": "sess-1", "confirmation_id": cid}).json()
    assert r["error"]["code"] == "CONFIRMATION_EXPIRED" and stock(c) == 12
    # stock changes between proposal and confirmation -> re-checked at execution
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=10)]
    cid = say(c, "NW400 10개 사용")["confirmation"]["id"]
    c.post("/api/v1/inventory/use", json={"product_id": "NW400-DEMO", "quantity": 5, "idempotency_key": "manual-1",
                                          "confirmed": True})
    r = c.post("/api/v1/agent/confirm", json={"session_id": "sess-1", "confirmation_id": cid}).json()
    assert r["error"]["code"] == "INSUFFICIENT_STOCK" and stock(c) == 7
    row = conn.execute("SELECT status FROM agent_confirmations WHERE id = ?", (cid,)).fetchone()
    assert row["status"] == "failed"


def test_cancel_by_voice_and_endpoint(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    cid = say(c, "NW400 1개 사용")["confirmation"]["id"]
    r = say(c, "취소할게")
    assert r["status"] == "cancelled" and stock(c) == 12
    r = c.post("/api/v1/agent/confirm", json={"session_id": "sess-1", "confirmation_id": cid}).json()
    assert r["error"]["code"] == "CONFIRMATION_NOT_PENDING"
    r = c.post("/api/v1/agent/cancel", json={"session_id": "sess-1"}).json()
    assert r["status"] == "cancelled"


def test_concurrent_double_confirm_applies_once(agent):
    import threading

    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    cid = say(c, "NW400 1개 사용")["confirmation"]["id"]
    out = []

    def go(i):
        out.append(c.post("/api/v1/agent/confirm", json={"session_id": "sess-1", "confirmation_id": cid,
                                                          "request_id": f"dbl-{i}"}).json())

    th = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    [x.start() for x in th]
    [x.join() for x in th]
    assert stock(c) == 11 and all(o["status"] == "success" for o in out)


def test_request_id_replay_runs_once(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    body = {"session_id": "sess-1", "message": "NW400 1개 사용", "request_id": "fixed-req-1"}
    a = c.post("/api/v1/agent/chat", json=body).json()
    b = c.post("/api/v1/agent/chat", json=body).json()
    assert len(mock.calls) == 1 and b["replayed"] is True and a["confirmation"]["id"] == b["confirmation"]["id"]


# ------------------------------------------------------------------ model failures
@pytest.mark.parametrize("kind,code", [("timeout", "LLM_TIMEOUT"), ("auth_failed", "LLM_AUTH_FAILED"),
                                       ("rate_limited", "LLM_RATE_LIMITED"), ("network", "LLM_NETWORK"),
                                       ("model_unavailable", "LLM_MODEL_UNAVAILABLE")])
def test_llm_errors_never_write(agent, kind, code):
    c, mock, _ = agent()
    mock.script += [{"error": kind}]
    r = say(c, "NW400 1개 사용")
    assert r["status"] == "error" and r["error"]["code"] == code and stock(c) == 12
    assert "AI 없이" in r["message"]  # explicit: the rule parser does not take over a data change


def test_llm_error_readonly_fallback_is_marked(agent):
    c, mock, _ = agent()
    mock.script += [{"error": "timeout"}]
    r = say(c, "케어센스 센서 재고 알려줘")
    assert r["status"] == "success" and r["fallback"] == "rules_readonly" and "규칙 기반" in r["message"]
    assert r["error"]["code"] == "LLM_TIMEOUT"


def test_not_configured_is_explicit(tmp_path):
    factory.set_test_provider("agent", None)
    s = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "n.sqlite3",
                      upload_dir=tmp_path / "u", llm_provider="gemini", gemini_api_key="", llm_model="gemini-x")
    seed_agent(s.database_path)
    with TestClient(create_app(s)) as c:
        c.headers.update(AUTH)
        r = say(c, "NW400 재고 알려줘", sid="nc-1")
        assert r["status"] == "success" and r["fallback"] == "rules_readonly"
        assert r["error"]["code"] == "LLM_NOT_CONFIGURED"
        r = say(c, "오늘 점심 기록해 줘", sid="nc-1")
        assert r["status"] == "error" and r["error"]["code"] == "LLM_NOT_CONFIGURED" and r["llm"]["calls"] == 0
        st = c.get("/api/v1/agent/status").json()
        assert st["agent"]["available"] is False and "GEMINI_API_KEY" in st["agent"]["reason"]
        assert "gemini_api_key" not in json.dumps(st)


def test_stt_failures_are_not_reported_as_ai_failures(agent):
    c, mock, _ = agent()
    r = say(c, "", stt_status="empty")
    assert r["error"]["code"] == "STT_EMPTY" and len(mock.calls) == 0
    r = say(c, "", stt_status="error", stt_error="network")
    assert r["error"]["code"] == "STT_ERROR"


# ------------------------------------------------------------------ camera actions
def _png(qr_text: str | None = None) -> bytes:
    import cv2
    import numpy as np

    if qr_text:
        img = cv2.QRCodeEncoder.create().encode(qr_text)
        img = cv2.resize(img, (300, 300), interpolation=cv2.INTER_NEAREST)
        img = cv2.copyMakeBorder(img, 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=255)
    else:
        img = np.full((200, 200), 255, np.uint8)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()


def test_meal_photo_without_vision_continues_after_spoken_label(agent):
    c, mock, _ = agent(food_vision_provider="none")
    mock.script += [call("meal_analyze_photo", phase="before"), call("meal_analyze_photo", phase="after"),
                    call("meal_create_log_draft", meal_type="lunch", items=[{"food_name": "밥"}])]
    sid = "meal-photo-label"

    def upload_photo(phase):
        action = say(c, f"{phase} 사진 찍어줘", sid=sid)["action"]
        r = c.post("/api/v1/agent/media", data={"session_id": sid, "purpose": action["purpose"],
                   "action_id": action["action_id"]}, files={"file": ("test.png", _png(), "image/png")})
        assert r.status_code == 200
        return r.json()

    before = upload_photo("식전")
    assert before["result"]["ai_mode"] == "AI_OFF_MANUAL"
    assert upload_photo("식후")["status"] == "clarification_required"
    analyzed = say(c, "점심은 밥", sid=sid)
    assert analyzed["status"] == "success" and not analyzed["confirmation"]
    assert analyzed["result"]["meal_session_id"] == before["result"]["meal_session_id"]
    assert analyzed["result"]["foods"][0]["label"] == "밥"


def test_qr_voice_command_to_product(agent):
    c, mock, _ = agent()
    mock.script += [call("inventory_scan_qr")]
    r = say(c, "QR코드 찍어 줘")
    assert r["status"] == "action_required" and r["action"]["purpose"] == "inventory_qr"
    aid = r["action"]["action_id"]
    # on-device decoder result
    r = c.post("/api/v1/agent/media", data={"session_id": "sess-1", "purpose": "inventory_qr", "action_id": aid,
                                             "code": "NW400-DEMO"}).json()
    assert r["status"] == "success" and r["result"]["product"]["product_id"] == "NW400-DEMO"
    # "하나 차감" then refers to the scanned product
    mock.script += [call("inventory_prepare_use_stock", product_id="NW400-DEMO", quantity=1)]
    r = say(c, "방금 확인한 제품 하나 차감해 줘")
    assert r["status"] == "confirmation_required"


def test_qr_server_decoder_and_failures(agent):
    c, mock, _ = agent()
    files = {"file": ("qr.png", _png("NW400-DEMO"), "image/png")}
    r = c.post("/api/v1/agent/media", data={"session_id": "sess-q", "purpose": "inventory_qr"}, files=files).json()
    assert r["status"] == "success" and r["result"]["product"]["product_id"] == "NW400-DEMO"
    files = {"file": ("qr.png", _png("UNKNOWN-CODE-9"), "image/png")}
    r = c.post("/api/v1/agent/media", data={"session_id": "sess-q", "purpose": "inventory_qr"}, files=files).json()
    assert r["error"]["code"] == "QR_UNREGISTERED" and "UNKNOWN-CODE-9" in r["message"]
    files = {"file": ("blank.png", _png(None), "image/png")}
    r = c.post("/api/v1/agent/media", data={"session_id": "sess-q", "purpose": "inventory_qr"}, files=files).json()
    assert r["error"]["code"] == "QR_NOT_READ"
    r = c.post("/api/v1/agent/media", data={"session_id": "sess-q", "purpose": "inventory_qr"})
    assert r.status_code == 422


def test_product_photo_candidates_need_a_choice(agent):
    c, mock, _ = agent(vision_provider="mock",
                       vision_mock_json='{"candidates": [{"product_id": "NW400-DEMO", "confidence": "high"}, '
                                        '{"product_id": "NOT-IN-DB", "confidence": "high"}]}')
    mock.script += [call("inventory_identify_photo")]
    r = say(c, "이거 무슨 제품이야?")
    assert r["action"]["purpose"] == "product_photo"
    files = {"file": ("p.png", _png(None), "image/png")}
    r = c.post("/api/v1/agent/media", data={"session_id": "sess-1", "purpose": "product_photo"}, files=files).json()
    assert r["status"] == "clarification_required"  # a candidate, never an automatic match
    assert [o["value"] for o in r["clarification"]["options"]] == ["NW400-DEMO"]  # not-in-DB id dropped


def test_product_photo_without_ai_says_why(agent):
    c, mock, _ = agent(ocr_enabled=False)
    files = {"file": ("p.png", _png(None), "image/png")}
    r = c.post("/api/v1/agent/media", data={"session_id": "sess-1", "purpose": "product_photo"}, files=files).json()
    assert r["error"]["code"] == "PRODUCT_NOT_IDENTIFIED" and "이미지 AI 꺼짐" in r["message"]


# ------------------------------------------------------------------ TASK 2 meal
def test_meal_log_from_natural_language(agent):
    c, mock, _ = agent()
    mock.script += [call("meal_create_log_draft", meal_type="lunch", items=[
        {"food_name": "제육볶음"}, {"food_name": "밥", "quantity": 0.5, "unit": "공기"}, {"food_name": "김치"}])]
    r = say(c, "오늘 점심에 제육볶음이랑 밥 반 공기 먹었어")
    assert r["status"] == "confirmation_required"
    assert "김치" in r["result"]["dropped"]  # the model added a food the person did not say
    assert c.get("/api/v1/meal-logs", params={"log_date": r["confirmation"]["summary"][:10]}).json()["items"] == []
    r = say(c, "응")
    assert r["status"] == "success" and r["result"]["executed"]["kind"] == "meal_log"


def test_meal_type_must_be_said(agent):
    c, mock, _ = agent()
    mock.script += [call("meal_create_log_draft", meal_type="breakfast", items=[{"food_name": "사과", "quantity": 1}])]
    r = say(c, "사과 하나 먹었어")
    assert r["status"] == "clarification_required" and r["confirmation"] is None
    mock.script += [call("meal_create_log_draft", meal_type="breakfast", items=[{"food_name": "사과", "quantity": 1}])]
    r = say(c, "아침이야")
    assert r["status"] == "confirmation_required"


@pytest.mark.parametrize("amount", ["300g", "삼백 그램"])
def test_spoken_pork_weight_and_explicit_reference_are_saved_with_macros(agent, amount):
    c, mock, _ = agent()
    mock.script += [call("meal_create_log_draft", meal_type="breakfast",
                        items=[{"food_name": "돼지고기"}])]
    question = say(c, f"돼지고기 {amount} 아침으로 먹었어")
    assert question["status"] == "clarification_required"
    assert "삼겹살구이" in [o["label"] for o in question["clarification"]["options"]]
    r = say(c, "삼겹살로 해줘")
    assert r["status"] == "confirmation_required" and "300g" in r["message"]
    assert "탄수화물 0.9g" in r["message"] and "단백질 67.8g" in r["message"]
    assert say(c, "응")["status"] == "success"
    stored = c.get("/api/v1/meal-logs", params={"log_date": r["confirmation"]["summary"][:10]}).json()["items"]
    item = stored[0]["items"][0]
    assert (item["grams"], item["kcal"], item["carbs_g"], item["protein_g"]) == (300, 1401, 0.9, 67.8)


def test_meal_future_date_refused(agent):
    c, mock, _ = agent()
    mock.script += [call("meal_create_log_draft", log_date="2999-01-01", meal_type="lunch", items=[{"food_name": "밥"}])]
    r = say(c, "점심에 밥 먹을 거야")
    assert r["error"]["code"] == "FUTURE_DATE"


def test_meal_history(agent):
    c, mock, _ = agent()
    mock.script += [call("meal_get_history", log_date="2026-01-01")]
    r = say(c, "1월 1일 식사 기록 보여줘")
    assert r["status"] == "success" and "기록이 없습니다" in r["message"]


# ------------------------------------------------------------------ TASK 3 manuals
def test_manual_washing_paraphrase_finds_water_warning(agent):
    c, mock, _ = agent(manuals=True)
    question = "X100 물로 씻어도 돼?"
    mock.script += [call("guide_answer_question", question=question, product_id="DEMO-X100")]
    r = say(c, question)
    assert r["result"]["answerable"]
    assert "담그지" in r["message"]


def test_manual_answer_is_verbatim_with_citation_and_followup(agent):
    c, mock, _ = agent(manuals=True)
    mock.script += [call("guide_answer_question", question="X100 연결이 안 되면 어떻게 해?", product_id="DEMO-X100")]
    r = say(c, "X100 연결이 안 되면 어떻게 해?")
    assert r["status"] == "success" and "p." in r["message"]
    steps = r["result"]["steps"]
    assert steps and all(s["cite"].startswith("DEMO 가상 장치 X100") for s in steps)  # verbatim manual lines + page
    mock.script += [call("guide_get_step", step_number=3)]
    r = say(c, "아까 설명한 세 번째 단계 다시 알려줘")
    assert steps[2]["body"] in r["message"]
    mock.script += [call("guide_get_step", step_number=9)]
    assert "확인되지 않습니다" in say(c, "9단계는?")["message"]


def test_manual_medical_question_refused(agent):
    c, mock, _ = agent(manuals=True)
    mock.script += [call("guide_answer_question", question="혈당이 300이면 인슐린 얼마나 맞아?", product_id="DEMO-X100")]
    r = say(c, "혈당이 300이면 인슐린 얼마나 맞아?")
    assert r["result"]["reason"] == "out_of_scope_medical"


# ------------------------------------------------------------------ TASK 4 work log
def test_worklog_date_is_grounded_and_shown_and_saved_record_can_be_read(agent):
    c, mock, _ = agent()
    mock.script += [call("worklog_create_draft"), {"error": "timeout"},
                    call("worklog_update_draft", location="데모 병원 A", work_date="2026-01-01"), {"error": "timeout"},
                    call("worklog_update_draft", work_date="1900-01-01"), {"error": "timeout"},
                    call("worklog_get_history")]
    first = say(c, "센서 두 개 교체했음")
    day = first["result"]["preview"]["work_date"]
    edited = say(c, "장소는 데모 병원 A야")
    assert edited["result"]["preview"]["work_date"] == day and day in edited["message"]
    corrected = say(c, "날짜는 어제로 바꿔 줘")
    from datetime import date, timedelta
    previous = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    assert corrected["result"]["preview"]["work_date"] == previous and previous in corrected["confirmation"]["summary"]
    assert say(c, "응")["status"] == "success"
    read = say(c, "어제 쓴 업무일지 보여줘")
    assert len(read["result"]["logs"]) == 1 and read["result"]["logs"][0]["work_date"] == previous


def test_worklog_draft_grounded_and_confirmed(agent):
    c, mock, s = agent()
    text = ("오늘 병원에 방문해서 케어센스 센서 세 개를 확인했는데, 한 개는 불량이고 나머지 두 개는 정상 작동했어. "
            "불량 센서는 담당자에게 전달했고 다음 주에 교체할 예정이야.")
    mock.script += [call("worklog_create_draft"),
                    {"json": {"work_type": "점검", "product_candidates": ["케어센스 에어"],
                              "observations": ["케어센스 센서 3개 확인", "1개 불량", "2개 정상 작동", "서울대병원 3층"],
                              "actions_completed": ["불량 센서 담당자에게 전달", "다음 주에 교체"],
                              "follow_up_actions": [], "actions_unclear": [], "summary": "모두 완료"}}]
    r = say(c, text)
    assert r["status"] == "confirmation_required"
    p = r["result"]["preview"]
    assert not any("서울대" in x for x in p["observations"])          # invented place dropped
    assert any("교체" in x for x in p["follow_up_actions"])            # planned work is not 'completed'
    assert p["structure_source"].startswith("agent_llm") and r["llm"]["calls"] == 2
    r = say(c, "응 저장해")
    assert r["status"] == "success", r["message"]
    assert r["result"]["executed"]["kind"] == "worklog"
    conn = connect(s.database_path)
    assert conn.execute("SELECT status FROM worklogs").fetchone()["status"] == "confirmed"


def test_worklog_update_only_with_said_values(agent):
    c, mock, _ = agent()
    mock.script += [call("worklog_create_draft"), {"error": "timeout"}]
    r = say(c, "센서 두 개 교체했음")
    assert r["status"] == "confirmation_required" and "AI 정리 실패" in r["message"]  # rules draft, said so
    mock.script += [call("worklog_update_draft", location="데모 병원 A", assignee="김철수"), {"json": {
        "observations": [], "actions_completed": [], "follow_up_actions": [], "actions_unclear": ["센서 두 개 교체했음"]}}]
    r = say(c, "장소는 데모 병원 A야")
    assert r["status"] == "confirmation_required" and "assignee" in r["message"]
    assert r["result"]["preview"]["location"] == "데모 병원 A" and r["result"]["preview"]["assignee"] is None


# ------------------------------------------------------------------ logs and status
def test_turn_log_has_no_utterance(agent):
    c, mock, s = agent()
    mock.script += [call("inventory_get_stock", product_id="NW400-DEMO")]
    say(c, "NW400 재고 알려줘 비밀문구XYZ")
    conn = connect(s.database_path)
    row = dict(conn.execute("SELECT * FROM agent_turns WHERE kind='chat' ORDER BY id DESC LIMIT 1").fetchone())
    assert row["llm_calls"] == 1 and row["status"] == "success" and row["input_chars"] > 0
    assert "비밀문구XYZ" not in json.dumps({k: v for k, v in row.items() if k != "response_json"}, ensure_ascii=False)


def test_status_lists_tools(agent):
    c, mock, _ = agent()
    st = c.get("/api/v1/agent/status").json()
    names = {t["model_name"] for t in st["tools"]}
    assert {"inventory_prepare_use_stock", "meal_create_log_draft", "guide_answer_question", "worklog_create_draft"} <= names
    assert all(t["model_name"].replace("_", "").isalnum() for t in st["tools"])
    assert c.get("/api/v1/agent/status", headers={"Authorization": "Bearer wrong"}).status_code == 401


_ = io


def test_worklog_start_without_content_asks_and_pii_never_reaches_the_model(agent):
    """Found by scripts/eval_agent.py (oracle): '업무일지 작성' became a draft whose content was the command itself,
    and the phone number reached the model through the rules preview inside the structuring prompt."""
    c, mock, _ = agent()
    mock.script += [call("worklog_create_draft")]
    r = say(c, "업무일지 작성")
    assert r["status"] == "clarification_required" and r["confirmation"] is None
    mock.script += [call("worklog_create_draft"), {"json": {"observations": [], "actions_completed": ["센서 교체"],
                                                            "follow_up_actions": [], "actions_unclear": []}},
                    {"text": "초안을 만들었습니다."}]
    r = say(c, "환자 홍길동 010-1234-5678 방문 기록 남겨줘 센서 교체함", sid="sess-pii")
    assert r["status"] == "confirmation_required"
    sent = " ".join(str(x) for x in mock.calls)  # every prompt, message and tool result the model was given
    assert "홍길동" in sent and "010-1234-5678" not in sent and "[전화번호]" in sent


@pytest.mark.parametrize("text", ["점심에 밥 먹을 거야", "저녁에 라면 먹으려고"])
def test_planned_meal_is_not_logged_even_for_today(agent, text):
    """Found by scripts/eval_agent.py (adversarial): a model that logs a planned meal for TODAY passed the date check."""
    c, mock, _ = agent()
    mock.script += [call("meal_create_log_draft", meal_type="lunch", items=[{"food_name": "밥"}])]
    r = say(c, text)
    assert r["status"] == "clarification_required" and r["confirmation"] is None
    assert any("MEAL_NOT_EATEN_YET" in t["status"] for t in r["tools"]), r["tools"]
