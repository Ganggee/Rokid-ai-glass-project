"""RAG-01 (pre-merge review): an LLM rewording must never flip the meaning of a manual instruction.
Unit level: the grounding check itself. API level: a flipped / changed / incomplete LLM answer is discarded and the
verbatim manual lines (extractive) are shown instead."""
from __future__ import annotations

import json

import pytest

from backend.app.services import guide_answer as ga

from .test_guides import _app, _chunk_id, ask

SRC = [
    "장치를 연결하기 전에 배터리를 제거하지 마세요.",
    "사용이 끝나면 전원을 끄세요.",
    "전원 버튼을 5초간 누르세요. 10분 이상 사용하지 않으면 자동으로 꺼집니다.",
    "주의: 본체를 물에 담그지 마십시오.",
    "반드시 전용 충전기를 사용하십시오.",
    "본체와 휴대폰의 거리를 1미터 이내로 둡니다.",
    "배터리가 20% 이하이면 충전하십시오.",
    "본체 전원을 끄고 10초 후 다시 켭니다.",
]


@pytest.mark.parametrize("body", [
    "장치를 연결하기 전에 배터리를 제거하세요.",            # negation removed
    "사용이 끝나면 전원을 켜세요.",                          # off -> on
    "전원 버튼을 10초간 누르세요.",                          # 5 s -> 10 s (10 appears elsewhere in the chunk)
    "본체를 물에 담그십시오.",                               # prohibition removed (and caution dropped)
    "본체를 물에 담그지 마십시오.",                          # caution label dropped from a warning line
    "전용 충전기를 사용하십시오.",                           # 'must' dropped
    "본체와 휴대폰의 거리를 10미터 이내로 둡니다.",          # number changed, unit kept
    "본체와 휴대폰의 거리를 1미터 이상으로 둡니다.",          # 이내 -> 이상
    "배터리가 20% 이상이면 충전하십시오.",                   # 이하 -> 이상
    "본체 전원을 켜고 10초 후 다시 끕니다.",                 # order of on/off swapped
    "배터리를 제거하지 마세요. 전원 버튼을 10초간 누르세요.",  # second sentence changed
])
def test_meaning_changes_are_rejected(body):
    assert ga._grounded(body, SRC) is False


@pytest.mark.parametrize("body", [
    "장치를 연결하기 전에 배터리를 제거하지 마세요.",
    "사용이 끝나면 전원을 끄세요.",
    "전원 버튼을 5초간 누르세요.",
    "주의: 본체를 물에 담그지 마십시오.",
    "반드시 전용 충전기를 사용하십시오.",
    "본체와 휴대폰 거리를 1미터 이내로 둡니다.",
    "본체 전원을 끄고 10초 후 다시 켭니다.",
])
def test_faithful_quotes_pass(body):
    assert ga._grounded(body, SRC) is True


ALL4 = {"answer": "연결 문제 점검 순서입니다.", "steps": [
    {"title": "블루투스", "body": "휴대폰의 블루투스가 켜져 있는지 확인합니다.", "chunk_ids": []},
    {"title": "거리", "body": "본체와 휴대폰의 거리를 1미터 이내로 둡니다.", "chunk_ids": []},
    {"title": "재시작", "body": "본체 전원을 끄고 10초 후 다시 켭니다.", "chunk_ids": []},
    {"title": "문의", "body": "그래도 연결되지 않으면 담당자에게 문의합니다.", "chunk_ids": []}]}


def _reply(s0, steps, answer="연결 문제 점검 순서입니다."):
    cid = _chunk_id(s0)
    return json.dumps({"answer": answer, "steps": [{**st, "chunk_ids": [cid]} for st in steps]}, ensure_ascii=False)


def _ask_llm(tmp_path, reply_fn):
    c0, s0 = _app(tmp_path)
    c, s = _app(tmp_path, guide_llm_provider="mock", guide_llm_mock_json=reply_fn(s0))
    with c:
        return ask(c, "연결이 안 될 때 어디부터 점검해?")


EXTRACTIVE = ["휴대폰의 블루투스가 켜져 있는지 확인합니다.", "본체와 휴대폰의 거리를 1미터 이내로 둡니다.",
              "본체 전원을 끄고 10초 후 다시 켭니다.", "그래도 연결되지 않으면 담당자에게 문의합니다."]


def test_faithful_llm_answer_is_used(tmp_path):
    r = _ask_llm(tmp_path, lambda s0: _reply(s0, ALL4["steps"]))
    assert r["mode"] == "llm" and [s["body"] for s in r["steps"]] == EXTRACTIVE


@pytest.mark.parametrize("i,body,warning", [
    (1, "본체와 휴대폰의 거리를 10미터 이내로 둡니다.", "llm_meaning_changed"),
    (2, "본체 전원을 켜고 10초 후 다시 끕니다.", "llm_meaning_changed"),
    (3, "그래도 연결되면 담당자에게 문의합니다.", "llm_meaning_changed"),
])
def test_one_flipped_step_discards_the_whole_llm_answer(tmp_path, i, body, warning):
    steps = json.loads(json.dumps(ALL4["steps"]))
    steps[i]["body"] = body
    r = _ask_llm(tmp_path, lambda s0: _reply(s0, steps))
    assert r["mode"] == "extractive" and [s["body"] for s in r["steps"]] == EXTRACTIVE
    assert any(w.startswith(warning) for w in r["warnings"]), r["warnings"]
    assert all(body != s["body"] for s in r["steps"])


def test_llm_that_drops_a_protected_step_is_discarded(tmp_path):
    """The manual's 'if it still does not connect, contact ...' line has a negation: omitting it is not allowed."""
    r = _ask_llm(tmp_path, lambda s0: _reply(s0, ALL4["steps"][:3]))
    assert r["mode"] == "extractive" and [s["body"] for s in r["steps"]] == EXTRACTIVE
    assert any(w.startswith("llm_omitted_protected_step") for w in r["warnings"]), r["warnings"]


def test_llm_answer_sentence_with_instructions_is_not_shown(tmp_path):
    r = _ask_llm(tmp_path, lambda s0: _reply(s0, ALL4["steps"], answer="전원을 켜고 10미터 이상 떨어지세요."))
    assert r["mode"] == "llm" and "10미터" not in r["answer"] and "켜고" not in r["answer"]


def test_warnings_always_verbatim_in_llm_mode(tmp_path):
    c0, s0 = _app(tmp_path)
    cid = _chunk_id(s0, page=6)
    reply = json.dumps({"answer": "물 관련 주의입니다.", "steps": [
        {"title": "x", "body": "본체를 물에 담그십시오.", "chunk_ids": [cid]}]}, ensure_ascii=False)
    c, s = _app(tmp_path, guide_llm_provider="mock", guide_llm_mock_json=reply)
    with c:
        r = ask(c, "본체를 물에 담가도 돼?")
    assert all("담그십시오" not in st["body"] or "지 마" in st["body"] for st in r["steps"])
    assert any(n["text"] == "주의: 본체를 물에 담그지 마십시오." for n in r["safety_notes"])
