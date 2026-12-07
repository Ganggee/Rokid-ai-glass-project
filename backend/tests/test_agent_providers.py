"""Provider layer without network: Gemini request/response conversion with a fake SDK client, error mapping,
settings (model/key resolution) and the gemini option of the existing feature calls (mock-injected).
None of this is a live Gemini call (that is scripts/agent_live_check.py, needs GEMINI_API_KEY)."""
from __future__ import annotations

import pytest
from google.genai import errors as gerrors
from google.genai import types

from backend.app.agent.llm import factory
from backend.app.agent.llm.base import ImagePart, LLMError, Message, ToolResult, ToolSpec
from backend.app.agent.llm.gemini import GeminiProvider
from backend.app.agent.llm.mock import MockProvider
from backend.app.config import load_settings


class FakeModels:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def generate_content(self, model, contents, config):
        self.requests.append({"model": model, "contents": contents, "config": config})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class FakeClient:
    def __init__(self, replies):
        self.models = FakeModels(replies)


def _resp(parts, finish="STOP"):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts), finish_reason=finish)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=120, candidates_token_count=15,
                                                                  thoughts_token_count=30))


SPEC = ToolSpec("inventory_get_stock", "stock", {"type": "object", "properties": {"product_id": {"type": "string"}}})


def test_function_call_parsed_and_thought_signature_returned_unchanged():
    call_part = types.Part(function_call=types.FunctionCall(id="fc1", name="inventory_get_stock",
                                                            args={"product_id": "NW400-DEMO"}),
                           thought_signature=b"sig-bytes")
    client = FakeClient([_resp([call_part]), _resp([types.Part(text="NW400 재고는 12개입니다.")])])
    g = GeminiProvider("k", "gemini-test-flash", client=client)
    r1 = g.chat("sys", [Message(role="user", text="NW400 재고?")], [SPEC])
    assert [(c.id, c.name, c.args) for c in r1.tool_calls] == [("fc1", "inventory_get_stock", {"product_id": "NW400-DEMO"})]
    assert r1.usage.input_tokens == 120 and r1.usage.output_tokens == 15 and r1.usage.thinking_tokens == 30
    cfg = client.models.requests[0]["config"]
    assert cfg.automatic_function_calling.disable is True
    decl = cfg.tools[0].function_declarations[0]
    assert decl.name == "inventory_get_stock" and decl.parameters_json_schema["type"] == "object"
    assert cfg.system_instruction == "sys" and client.models.requests[0]["model"] == "gemini-test-flash"
    msgs = [Message(role="user", text="NW400 재고?"),
            Message(role="assistant", tool_calls=r1.tool_calls, provider_state=r1.provider_state),
            Message(role="tool", tool_results=[ToolResult("fc1", "inventory_get_stock", {"stock_qty": 12})])]
    r2 = g.chat("sys", msgs, [SPEC])
    sent = client.models.requests[1]["contents"]
    assert sent[1].parts[0].thought_signature == b"sig-bytes"  # exactly as received
    fr = sent[2].parts[0].function_response
    assert fr.id == "fc1" and fr.name == "inventory_get_stock" and fr.response == {"stock_qty": 12}
    assert r2.text == "NW400 재고는 12개입니다." and not r2.tool_calls


def test_thought_text_is_not_shown_and_images_are_sent():
    client = FakeClient([_resp([types.Part(text="internal reasoning", thought=True), types.Part(text="답")])])
    g = GeminiProvider("k", "m", client=client)
    r = g.chat("", [Message(role="user", text="이거 뭐야", images=[ImagePart("image/jpeg", b"\xff\xd8jpeg")])], [])
    assert r.text == "답"
    parts = client.models.requests[0]["contents"][0].parts
    assert parts[1].inline_data.mime_type == "image/jpeg" and parts[1].inline_data.data == b"\xff\xd8jpeg"


@pytest.mark.parametrize("code,kind", [(401, "auth_failed"), (403, "auth_failed"), (429, "rate_limited"),
                                       (404, "model_unavailable"), (400, "bad_request"), (503, "provider_error")])
def test_api_errors_are_mapped(code, kind):
    exc = (gerrors.ClientError if code < 500 else gerrors.ServerError)(code, {"error": {"message": "x", "status": "S"}})
    g = GeminiProvider("k", "m", client=FakeClient([exc]))
    with pytest.raises(LLMError) as e:
        g.chat("", [Message(role="user", text="hi")], [])
    assert e.value.kind == kind and "k" not in e.value.message.split()


def test_timeout_and_network_errors():
    class ReadTimeout(Exception):
        pass

    g = GeminiProvider("k", "m", client=FakeClient([ReadTimeout("timed out"), ConnectionError("refused")]))
    with pytest.raises(LLMError) as e:
        g.chat("", [Message(role="user", text="hi")], [])
    assert e.value.kind == "timeout" and e.value.retryable
    with pytest.raises(LLMError) as e:
        g.chat("", [Message(role="user", text="hi")], [])
    assert e.value.kind == "network"


def test_malformed_call_and_empty_candidates():
    g = GeminiProvider("k", "m", client=FakeClient([_resp([], finish="MALFORMED_FUNCTION_CALL"),
                                                    types.GenerateContentResponse(candidates=[])]))
    with pytest.raises(LLMError) as e:
        g.chat("", [Message(role="user", text="hi")], [SPEC])
    assert e.value.kind == "bad_response"
    with pytest.raises(LLMError) as e:
        g.chat("", [Message(role="user", text="hi")], [SPEC])
    assert e.value.kind == "bad_response"


def test_generate_json_uses_schema():
    client = FakeClient([_resp([types.Part(text='{"observations": ["a"]}')]), _resp([types.Part(text="not json")])])
    g = GeminiProvider("k", "m", client=client)
    data, _ = g.generate_json("s", "u", {"type": "object"})
    assert data == {"observations": ["a"]}
    cfg = client.models.requests[0]["config"]
    assert cfg.response_mime_type == "application/json" and cfg.response_json_schema == {"type": "object"}
    with pytest.raises(LLMError) as e:
        g.generate_json("s", "u", {"type": "object"})
    assert e.value.kind == "bad_response"


def test_missing_key_or_model_is_a_config_error():
    with pytest.raises(LLMError) as e:
        GeminiProvider("", "m")
    assert e.value.kind == "not_configured" and "GEMINI_API_KEY" in e.value.message
    with pytest.raises(LLMError) as e:
        GeminiProvider("k", "")
    assert "LLM_MODEL" in e.value.message


def test_settings_model_and_key_resolution(tmp_path, monkeypatch):
    for k in ("VISION_MODEL", "FOOD_VISION_MODEL", "WORKLOG_LLM_MODEL", "GUIDE_LLM_MODEL", "VISION_API_KEY",
              "FOOD_VISION_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_MODEL", "gemini-flash-x")
    monkeypatch.setenv("GEMINI_API_KEY", "secret-123")
    monkeypatch.setenv("VISION_PROVIDER", "gemini")
    monkeypatch.setenv("FOOD_VISION_PROVIDER", "anthropic")
    s = load_settings(env_file=tmp_path / "none.env", api_token="t" * 20)
    assert s.llm_provider == "gemini" and s.llm_model == "gemini-flash-x"
    assert s.vision_model == "gemini-flash-x" and s.vision_api_key == "secret-123"  # gemini feature -> LLM_MODEL/key
    assert s.food_vision_model == "claude-sonnet-5-5" and s.food_vision_api_key == ""  # other providers unchanged
    monkeypatch.setenv("VISION_MODEL", "gemini-image-y")
    assert load_settings(env_file=tmp_path / "none.env", api_token="t" * 20).vision_model == "gemini-image-y"
    st = factory.provider_status(s)
    assert st["available"] is True and "secret" not in repr(st)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(RuntimeError):
        load_settings(env_file=tmp_path / "none.env", api_token="t" * 20)


def test_feature_gemini_option_product_photo(conn, settings):
    from dataclasses import replace

    from backend.app.services import vision_product

    s = replace(settings, vision_provider="gemini", vision_api_key="k", vision_model="m")
    mock = MockProvider([{"text": '{"candidates": [{"product_id": "HICARDI-PATCH", "confidence": "medium", '
                                  '"reason": "label"}, {"product_id": "FAKE", "confidence": "high"}]}'},
                         {"error": "auth_failed"}])
    factory.set_test_provider("vision", mock)
    try:
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (64, 64), "white").save(buf, "PNG")
        r = vision_product.suggest(conn, buf.getvalue(), s)
        assert [c["product"]["product_id"] for c in r["candidates"]] == ["HICARDI-PATCH"] and r["ignored_ids"] == ["FAKE"]
        assert mock.calls[0]["images"] == 1
        r = vision_product.suggest(conn, buf.getvalue(), s)
        assert r["candidates"] == [] and r["error"] == "auth_failed"
    finally:
        factory.set_test_provider("vision", None)


def test_feature_gemini_option_worklog_and_guide(settings):
    from dataclasses import replace

    from backend.app.services import guide_answer, worklog_llm

    s = replace(settings, worklog_llm_provider="gemini", worklog_llm_api_key="k", guide_llm_provider="gemini",
                guide_llm_api_key="k", guide_llm_external_allowed=True)
    factory.set_test_provider("worklog", MockProvider([{"text": '{"observations": []}'}, {"error": "timeout"}]))
    factory.set_test_provider("guide", MockProvider([{"error": "rate_limited"}]))
    try:
        assert worklog_llm.call_provider(s, "센서 교체", {"work_type": "x", "product_candidates": [], "observations": [],
                                                          "actions_completed": [], "follow_up_actions": [],
                                                          "actions_unclear": []}) == ("ok", '{"observations": []}')
        st, _ = worklog_llm.call_provider(s, "t", {"work_type": "x", "product_candidates": [], "observations": [],
                                                   "actions_completed": [], "follow_up_actions": [], "actions_unclear": []})
        assert st == "timeout"
        assert guide_answer._llm_call(s, "q", [])[0] == "rate_limited"
    finally:
        factory.set_test_provider("worklog", None)
        factory.set_test_provider("guide", None)
