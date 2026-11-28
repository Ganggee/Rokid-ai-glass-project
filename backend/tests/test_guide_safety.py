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


# independent review round 2: paraphrases the feature check accepted although the instruction changed
SRC2 = SRC + ["센서를 제거하지 마세요.", "센서를 제거하면 안됩니다.", "젖은 손으로 사용을 삼가십시오.", "케이블을 연결하기 전에 확인합니다.",
              "버튼을 5초간 누르고 10초 후 놓습니다.", "배터리가 20% 이상 80% 이하일 때 사용합니다.", "버튼을 5초 넘게 누릅니다.",
              "매주 교정해야 합니다.", "케이블을 뽑은 후 보관합니다.", "Turn the device off before cleaning.", "파란색 표시등이 켜집니다.",
              "본체 전원을 끄고 10초 후 다시 켭니다.", "그래도 연결되지 않으면 담당자에게 문의합니다."]


@pytest.mark.parametrize("body", [
    "본체 전원을 끄고 10초 후 다시 켭니다 본체를 물로 세척합니다.",   # extra instruction inside the 30 % slack
    "그래도 연결되지 않으면 담당자에게 문의하지 않아도 됩니다.",
    "센서를 제거하지 않으면 안 됩니다.",                              # double negative: don't -> must
    "센서를 제거하세요.",                                            # 하면 안됩니다 (no space) dropped
    "젖은 손으로 사용을 하십시오.",                                  # 삼가십시오 -> 하십시오
    "케이블을 연결한 후에 확인합니다.",                              # before -> after
    "버튼을 10초간 누르고 5초 후 놓습니다.",                         # numbers swapped between clauses
    "배터리가 20% 이하 80% 이상일 때 사용합니다.",                   # limits swapped
    "버튼을 5초 안에 누릅니다.",                                     # 넘게 -> 안에
    "매주 교정할 수 있습니다.",                                       # must -> may
    "케이블을 꽂은 후 보관합니다.",                                   # 뽑은 -> 꽂은
    "Turn the device on after cleaning.",
    "빨간색 표시등이 켜집니다.",                                     # colour changed
])
def test_reviewer_paraphrases_are_rejected(body):
    assert ga._grounded(body, SRC2) is False


@pytest.mark.parametrize("body", [
    "장치를 연결하기 전에 배터리를 제거하지 마세요.",
    "사용이 끝나면 전원을 끄세요.",
    "전원 버튼을 5초간 누르세요.",
    "주의: 본체를 물에 담그지 마십시오.",
    "반드시 전용 충전기를 사용하십시오.",
    "본체와  휴대폰의 거리를 1미터 이내로 둡니다",                # only spacing / punctuation differ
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


def test_reviewer_api_attack_and_reordered_steps_fall_back(tmp_path):
    bad = [ALL4["steps"][0], ALL4["steps"][1],
           {"title": "재시작", "body": "본체 전원을 끄고 10초 후 다시 켭니다 본체를 물로 세척합니다."},
           {"title": "문의", "body": "그래도 연결되지 않으면 담당자에게 문의하지 않아도 됩니다."}]
    r = _ask_llm(tmp_path / "a", lambda s0: _reply(s0, bad))
    assert r["mode"] == "extractive" and [x["body"] for x in r["steps"]] == EXTRACTIVE
    swapped = [ALL4["steps"][0], ALL4["steps"][2], ALL4["steps"][1], ALL4["steps"][3]]   # restart before distance
    r = _ask_llm(tmp_path / "b", lambda s0: _reply(s0, swapped))
    assert r["mode"] == "extractive" and any(w.startswith("llm_changed_step_order") for w in r["warnings"]), r["warnings"]


# independent review round 3
def test_signs_and_decimals_are_kept_and_compared():
    src = ["-20°C 이하에서는 본체를 보관하지 마십시오.\n1.5미터 이상 높이에서 떨어뜨리지 마십시오."]
    assert ga._sentences(src[0]) == ["-20°C 이하에서는 본체를 보관하지 마십시오.", "1.5미터 이상 높이에서 떨어뜨리지 마십시오."]
    ok, _, matched = ga.check_meaning("-20°C 이하에서는 본체를 보관하지 마십시오.", src)
    assert ok and matched == ["-20°C 이하에서는 본체를 보관하지 마십시오."]          # shown with the sign
    assert ga._grounded("20°C 이하에서는 본체를 보관하지 마십시오.", src) is False
    assert ga._grounded("15미터 이상 높이에서 떨어뜨리지 마십시오.", src) is False
    assert ga._grounded("1. 5미터 이상 높이에서 떨어뜨리지 마십시오.", src) is False


OTHER = "본체 전원 버튼을 3초간 눌러 파란색 표시등이 깜박이게 합니다."   # p.3 pairing step, not a p.5 step


@pytest.mark.parametrize("steps,warning", [
    (ALL4["steps"][:2] + [{"title": "x", "body": OTHER}] + ALL4["steps"][2:], "llm_added_sentence"),  # other procedure
    ([ALL4["steps"][3]] + ALL4["steps"], "llm_repeated_step"),                          # 'contact staff' first
])
def test_inserted_or_repeated_sentences_fall_back(tmp_path, steps, warning):
    def reply(s0):
        cid5, cid3 = _chunk_id(s0), _chunk_id(s0, page=3)
        return json.dumps({"answer": OTHER, "steps": [{**st, "chunk_ids": [cid3 if st["body"] == OTHER else cid5]}
                                                      for st in steps]}, ensure_ascii=False)
    r = _ask_llm(tmp_path, reply)
    assert r["mode"] == "extractive" and [x["body"] for x in r["steps"]] == EXTRACTIVE
    assert any(w.startswith(warning) for w in r["warnings"]), r["warnings"]


def test_llm_framing_sentence_is_never_shown(tmp_path):
    r = _ask_llm(tmp_path, lambda s0: _reply(s0, ALL4["steps"], answer=OTHER))
    assert r["mode"] == "llm" and OTHER not in r["answer"]


# independent review round 4 (unit level: llm_steps with the mock provider)
class _S:
    guide_llm_provider = "mock"

    def __init__(self, reply):
        self.guide_llm_mock_json = json.dumps(reply, ensure_ascii=False)


def _hit(cid, content, page=1):
    return {"chunk_id": cid, "content": content, "document_id": "d", "title": "T", "version": "1", "page": page,
            "section": "s", "excerpt": content[:40]}


def test_llm_is_not_used_when_there_are_no_manual_steps_to_check():
    hits = [_hit(1, "1. 본체 전원을 끄지 마십시오.\n2. 블루투스 앱을 다시 엽니다.\n3. 본체를 거치대에서 분리합니다.")]
    reply = {"steps": [{"body": "본체를 거치대에서 분리합니다. 블루투스 앱을 다시 엽니다.", "chunk_ids": [1]}]}
    steps, _, warn = ga.llm_steps(_S(reply), "블루투스 오류", hits, extractive=[])
    assert steps is None and any("no_manual_steps_to_check" in w for w in warn)


def test_shown_steps_are_the_manual_steps_not_a_lookalike_line():
    content = "1. 세척수 온도를 <40°C로 맞춥니다.\n2. 1,2번 패드를 분리합니다.\n세척수 온도를 40°C로 맞춥니다."
    hits = [_hit(1, content), _hit(2, "다른 절의 내용입니다.", page=3)]
    extractive = ga.steps_from_chunks(hits)
    assert [e["body"] for e in extractive] == ["세척수 온도를 <40°C로 맞춥니다.", "1,2번 패드를 분리합니다."]
    reply = {"steps": [{"body": "세척수 온도를 <40°C로 맞춥니다.", "chunk_ids": [1, 2]},
                       {"body": "1,2번 패드를 분리합니다.", "chunk_ids": [1]}]}
    steps, _, _ = ga.llm_steps(_S(reply), "세척", hits, extractive=extractive)
    assert [s["body"] for s in steps] == ["세척수 온도를 <40°C로 맞춥니다.", "1,2번 패드를 분리합니다."]
    assert all(c["page"] == 1 for s in steps for c in s["citations"])      # the LLM's extra citation is not shown
    assert ga._grounded("세척수 온도를 40°C로 맞춥니다.", ["세척수 온도를 <40°C로 맞춥니다."]) is False
    assert ga._grounded("12번 패드를 분리합니다.", ["1,2번 패드를 분리합니다."]) is False


def test_circled_step_numbers_survive_ingest():
    from backend.app.services import manual_ingest as mi

    assert mi._circled("① 전원을 켭니다.\n③ 표시등을 확인합니다.") == "1. 전원을 켭니다.\n3. 표시등을 확인합니다."
    assert mi._circled("②\u00a0전원을 켭니다.") == "2. 전원을 켭니다."
    for text in ("①번 버튼을 3초간 누릅니다.", "①-② 단계를 반복하지 마십시오.", "①②③ 순서", "버튼 ① 을 누릅니다.",
                 "③ 과 ④ 를 연결합니다.", "⑤ 와 ⑥ 사이를 닦습니다.", "① ~ ③ 단계를 반복합니다."):
        assert mi._circled(text) == text                                   # not a list marker: left to NFKC


@pytest.mark.parametrize("reply", ['{"steps": [{"body": "x", "chunk_ids": 5}]}', '{"steps": [{"body": "x", "chunk_ids": true}]}',
                                   "[" * 100000 + "]" * 100000, '{"steps":' * 50000 + "1" + "}" * 50000])
def test_malformed_llm_reply_falls_back_not_500(tmp_path, reply):
    r = _ask_llm(tmp_path, lambda s0: reply)
    assert r["mode"] == "extractive" and [x["body"] for x in r["steps"]] == EXTRACTIVE
