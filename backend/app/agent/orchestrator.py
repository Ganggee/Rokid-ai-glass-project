"""Agent Orchestrator: one user turn.

chat:  load session -> (bare yes/cancel while a confirmation is pending: handled in code, no model) ->
       model call with tools (function calling, one call understands intent AND picks the tool) ->
       registry lookup -> argument validation -> handler (server-side grounding + business checks) ->
       data result: rendered by the server, or sent back to the model when the tool is non-terminal
       (at most LLM_MAX_TOOL_ROUNDS model calls) -> response {status, message, confirmation|action|clarification}
media: camera result for a pending capture action (media.py)
confirm / cancel: confirmations.py

Model failures never fall back to a data change: with AGENT_RULES_FALLBACK=readonly only a clearly identified stock
LOOKUP is answered by the existing rule parser, and the answer is marked as such.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime
from typing import Any

from .. import errors
from ..db import utcnow, write_transaction
from ..errors import ApiError
from ..services import drug_info
from ..services.diary_parser import get_tz
from . import confirmations, media, prompts
from . import session as sessions
from .grounding import non_korean_transcript, plain_affirmation, plain_cancel, quantity_reply, redact
from .llm.base import ImagePart, LLMError, Message, ToolCall, ToolResult, Usage
from .llm.factory import build_agent_provider
from .tools import Outcome, ToolArgError, ToolContext, registry, validate_args
from .tools.meal import select_nutrition_reference

STATUS = {"data": "success", "confirm": "confirmation_required", "action": "action_required",
          "clarify": "clarification_required", "cancelled": "cancelled", "error": "error"}
PRIORITY = ("error", "confirm", "action", "clarify", "cancelled", "data")
LLM_MESSAGES = {
    "not_configured": "AI 에이전트가 설정되지 않았습니다 (서버 LLM 설정 필요).",
    "auth_failed": "AI 서비스 인증에 실패했습니다 (서버 API 키 확인 필요).",
    "rate_limited": "AI 서비스 요청 한도를 초과했습니다. 잠시 후 다시 시도하세요.",
    "timeout": "AI 응답 시간이 초과되었습니다. 다시 말씀해 주세요.",
    "network": "AI 서비스에 연결할 수 없습니다 (서버 네트워크).",
    "model_unavailable": "설정된 AI 모델을 사용할 수 없습니다 (LLM_MODEL 확인 필요).",
    "blocked": "AI가 이 요청에 답하지 않았습니다. 다르게 말씀해 주세요.",
    "bad_response": "AI 응답을 해석하지 못했습니다. 다시 말씀해 주세요.",
}
_COMPLETION_CLAIM = ("처리했습니다", "차감했습니다", "저장했습니다", "완료했습니다", "완료되었습니다", "기록했습니다",
                     "사용 처리 완료", "저장 완료")

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(session_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(session_id, threading.Lock())


class Turn:
    """Accounting for one request (written to agent_turns; no utterance text, no image, no key)."""

    def __init__(self, kind: str, session_id: str, request_id: str | None, input_type: str | None, input_chars: int):
        self.kind, self.session_id, self.input_type, self.input_chars = kind, session_id, input_type, input_chars
        self.request_id = request_id or f"srv-{uuid.uuid4().hex}"
        self.t0 = time.monotonic()
        self.usage = Usage()
        self.llm_calls = 0
        self.llm_ms = 0
        self.provider = None
        self.model = None
        self.live = None
        self.tools: list[dict[str, Any]] = []
        self.fallback = None

    def add_llm(self, resp) -> None:
        self.llm_calls += 1
        self.llm_ms += resp.latency_ms
        self.usage.add(resp.usage)


def _start(conn, t: Turn) -> dict[str, Any] | None:
    """Request idempotency: the same request_id returns the stored response (a retried POST never runs twice)."""
    row = conn.execute("SELECT response_json, status FROM agent_turns WHERE request_id = ?", (t.request_id,)).fetchone()
    if row is not None:
        if row["response_json"]:
            return {**json.loads(row["response_json"]), "replayed": True}
        raise ApiError(409, "REQUEST_IN_PROGRESS", "This request_id is still being processed")
    with write_transaction(conn):
        conn.execute("INSERT INTO agent_turns(request_id, session_id, kind, at, input_type, input_chars, status) "
                     "VALUES (?,?,?,?,?,?, 'processing')", (t.request_id, t.session_id, t.kind, utcnow(), t.input_type,
                                                            t.input_chars))
    return None


def _finish(conn, t: Turn, resp: dict[str, Any]) -> dict[str, Any]:
    resp["request_id"] = t.request_id
    resp["llm"] = {"provider": t.provider, "model": t.model, "live": t.live, "calls": t.llm_calls,
                   "input_tokens": t.usage.input_tokens, "output_tokens": t.usage.output_tokens,
                   "thinking_tokens": t.usage.thinking_tokens, "latency_ms": t.llm_ms}
    resp["tools"] = t.tools
    resp["latency_ms"] = int((time.monotonic() - t.t0) * 1000)
    resp["fallback"] = t.fallback
    if t.live is False:
        resp["is_demo"] = True  # a mock model answered: never presented as a real AI result
    with write_transaction(conn):
        conn.execute("""UPDATE agent_turns SET status = ?, error_code = ?, provider = ?, model = ?, llm_live = ?, llm_calls = ?,
                        tool_calls_json = ?, tokens_in = ?, tokens_out = ?, llm_latency_ms = ?, latency_ms = ?, fallback = ?,
                        response_json = ? WHERE request_id = ?""",
                     (resp["status"], (resp.get("error") or {}).get("code"), t.provider, t.model,
                      None if t.live is None else int(t.live), t.llm_calls, json.dumps(t.tools, ensure_ascii=False),
                      t.usage.input_tokens, t.usage.output_tokens + t.usage.thinking_tokens, t.llm_ms, resp["latency_ms"],
                      t.fallback, json.dumps(resp, ensure_ascii=False, default=str), t.request_id))
    return resp


def _response(session, outcomes: list[Outcome], extra_text: str = "") -> dict[str, Any]:
    if not outcomes:
        return {"status": "success", "message": extra_text, "session_id": session.session_id, "confirmation": None,
                "action": None, "clarification": None, "result": None, "error": None, "is_demo": False}
    top = min(outcomes, key=lambda o: PRIORITY.index(o.kind))
    msgs = [o.message for o in outcomes if o.kind == "data" and o.message and o is not top] + [top.message]
    return {
        "status": STATUS[top.kind], "message": " ".join(m for m in msgs if m).strip() or extra_text,
        "session_id": session.session_id, "confirmation": top.confirmation, "action": top.action,
        "clarification": top.clarification,
        "result": {k: v for o in outcomes for k, v in (o.data or {}).items()} or None,
        "error": {"code": top.error_code or "AGENT_ERROR", "message": top.message} if top.kind == "error" else None,
        "is_demo": any(bool((o.data or {}).get("is_demo")) for o in outcomes),
    }


def _error(session, code: str, message: str, retryable: bool = False) -> dict[str, Any]:
    r = _response(session, [Outcome("error", message=message, error_code=code)])
    r["error"]["retryable"] = retryable
    return r


def _redact_obj(obj: Any) -> Any:
    """Tool results go back to the model: mask identifiers in every string (drafts can quote the raw utterance)."""
    if isinstance(obj, str):
        return redact(obj)[0]
    if isinstance(obj, list):
        return [_redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact_obj(v) for k, v in obj.items()}
    return obj


def _now(settings) -> datetime:
    return datetime.now(get_tz(settings.app_timezone))


# ------------------------------------------------------------------ confirm / cancel
def _apply_confirm(conn, settings, s, t: Turn, confirmation_id: str) -> dict[str, Any]:
    t.tools.append({"name": "confirm", "status": "requested"})
    try:
        r = confirmations.confirm(conn, settings, s.session_id, confirmation_id)
    except ApiError as exc:
        t.tools[-1]["status"] = exc.code
        msg = {confirmations.EXPIRED: "확인 시간이 지나 처리하지 않았습니다. 다시 요청해 주세요.",
               confirmations.NOT_FOUND: "확인할 작업을 찾지 못했습니다. 변경된 데이터는 없습니다.",
               confirmations.NOT_PENDING: "이미 취소되었거나 바뀐 요청입니다. 변경된 데이터는 없습니다.",
               errors.INSUFFICIENT_STOCK: "재고가 부족해 처리하지 않았습니다 (확인 사이에 재고가 바뀜). " + exc.message,
               }.get(exc.code, f"처리하지 못했습니다: {exc.message}")
        return _error(s, exc.code, msg)
    res = r["result"]
    t.tools[-1]["status"] = "executed" if not r["replayed"] else "replayed"
    if res.get("kind") in ("inventory_use", "inventory_receive") and s.state.get("last_product", {}).get("product_id") == res["product_id"]:
        s.state["last_product"]["stock_qty"] = res["stock_after"]
    if res.get("kind") == "meal_log":
        s.state.pop("meal_draft", None)
    if res.get("kind") == "worklog":
        s.state.pop("worklog_id", None)
        s.state.pop("worklog_preview_unclear", None)
    msg = res.get("message", "처리했습니다.") + (" (이미 처리된 요청 - 중복 반영 없음)" if r["replayed"] else "")
    out = _response(s, [Outcome("data", message=msg, data={"executed": {k: v for k, v in res.items() if k != "message"}})])
    out["replayed_execution"] = r["replayed"]
    return out


def confirm(conn, settings, session_id: str, confirmation_id: str, request_id: str | None) -> dict[str, Any]:
    with _lock(session_id):
        s = sessions.load(conn, session_id, settings.agent_session_ttl_minutes)
        t = Turn("confirm", session_id, request_id, "button", 0)
        prev = _start(conn, t)
        if prev:
            return prev
        resp = _apply_confirm(conn, settings, s, t, confirmation_id)
        s.remember("user", "(확인 버튼)")
        s.remember("assistant", resp["message"])
        sessions.save(conn, s, settings.agent_session_ttl_minutes, settings.agent_history_turns)
        return _finish(conn, t, resp)


def cancel(conn, settings, session_id: str, confirmation_id: str | None, request_id: str | None) -> dict[str, Any]:
    with _lock(session_id):
        s = sessions.load(conn, session_id, settings.agent_session_ttl_minutes)
        t = Turn("cancel", session_id, request_id, "button", 0)
        prev = _start(conn, t)
        if prev:
            return prev
        ids = confirmations.cancel(conn, session_id, confirmation_id)
        s.state.pop("pending_action", None)
        s.state.pop("pending_use_quantity", None)
        s.state.pop("meal_reference_choice", None)
        msg = "취소했습니다. 변경된 데이터는 없습니다." if ids else "취소할 확인 요청이 없습니다. 변경된 데이터는 없습니다."
        resp = _response(s, [Outcome("cancelled", message=msg, data={"cancelled": ids})])
        s.remember("user", "(취소 버튼)")
        s.remember("assistant", msg)
        sessions.save(conn, s, settings.agent_session_ttl_minutes, settings.agent_history_turns)
        return _finish(conn, t, resp)


# ------------------------------------------------------------------ chat
def _rules_fallback(conn, settings, s, t: Turn, text: str, err: LLMError) -> dict[str, Any] | None:
    """Read-only stock lookup by the existing rule parser when the model is unavailable. Never prepares a change."""
    if settings.agent_rules_fallback != "readonly":
        return None
    from ..services import inventory_service as inv

    cmd = inv.parse_command(conn, text)
    if cmd["intent"] == "query_stock" and cmd["product"] and not any(w in text for w in ("사용", "차감", "썼", "빼")):
        p = cmd["product"]
        t.fallback = "rules_readonly"
        s.state["last_product"] = {k: p[k] for k in ("product_id", "product_name", "stock_qty", "unit")}
        msg = f"[AI 연결 실패 - 규칙 기반 조회] {p['product_name']} 재고 {p['stock_qty']}개."
        r = _response(s, [Outcome("data", message=msg, data={"product": s.state["last_product"]})])
        r["error"] = {"code": f"LLM_{err.kind.upper()}", "message": LLM_MESSAGES.get(err.kind, err.message),
                      "retryable": err.retryable}
        return r
    if cmd["intent"] == "use":
        t.fallback = "rules_refused_write"
        return _error(s, f"LLM_{err.kind.upper()}", LLM_MESSAGES.get(err.kind, "AI 오류") +
                      " AI 없이 음성으로 재고를 차감하지 않습니다. 재고 화면 버튼으로 처리하세요.", err.retryable)
    return None


def _run_tool(ctx: ToolContext, t: Turn, call, mutated_this_round: list[str]) -> tuple[Outcome | None, dict[str, Any]]:
    """-> (outcome or None, content for the model)."""
    tool = registry().get(call.name)
    rec = {"name": call.name, "status": "ok"}
    t.tools.append(rec)
    if tool is None:
        rec["status"] = "unknown_tool"
        return None, {"error": f"unknown tool {call.name[:60]}; use only the declared tools"}
    try:
        args = validate_args(call.args, tool.parameters)
    except ToolArgError as exc:
        rec["status"] = "invalid_args"
        return None, {"error": "invalid arguments: " + exc.message}
    if tool.mutates and mutated_this_round:
        rec["status"] = "rejected_second_change"
        return None, {"error": "only one data change can be prepared per turn"}
    try:
        out = tool.handler(ctx, args)
    except ApiError as exc:
        out = Outcome("error", message=exc.message, error_code=exc.code)
    rec["status"] = out.kind if not out.error_code else f"{out.kind}:{out.error_code}"
    if tool.mutates and out.kind == "confirm":
        mutated_this_round.append(tool.name)
    content = out.for_model if out.for_model is not None else {"status": out.kind, "message": out.message, **(out.data or {})}
    return out, content


def chat(conn, settings, session_id: str, text: str, *, request_id: str | None = None, input_type: str = "voice",
         confirmation_id: str | None = None, image: Any = None, auto_listening: bool = False) -> dict[str, Any]:
    text = (text or "").strip()[:1000]
    with _lock(session_id):
        s = sessions.load(conn, session_id, settings.agent_session_ttl_minutes)
        t = Turn("chat", session_id, request_id, input_type, len(text))
        prev = _start(conn, t)
        if prev:
            return prev
        resp = _chat(conn, settings, s, t, text, input_type, confirmation_id, image, auto_listening)
        if resp["status"] != "clarification_required":
            s.state.pop("pending_use_quantity", None)
        if s.expired_previous:
            resp["session_note"] = "이전 대화가 만료되어 새 대화로 시작했습니다."
        s.remember("user", text)
        s.remember("assistant", resp["message"])
        sessions.save(conn, s, settings.agent_session_ttl_minutes, settings.agent_history_turns)
        return _finish(conn, t, resp)


def _chat(conn, settings, s, t: Turn, text: str, input_type: str, confirmation_id: str | None, image,
          auto_listening: bool) -> dict[str, Any]:
    if not text:
        return _error(s, "EMPTY_INPUT", "음성이 인식되지 않았습니다. 다시 말씀해 주세요.")
    if input_type == "voice" and non_korean_transcript(text):
        # Chinese characters without any Hangul: the device recogniser picked the wrong language. Never act on it.
        t.tools.append({"name": "stt_guard", "status": "non_korean"})
        return _error(s, "STT_NON_KOREAN", f"한국어가 아닌 문장으로 인식되었습니다(\"{text[:30]}\"). 다시 말씀해 주세요. "
                                           "변경된 데이터는 없습니다.")
    pend = confirmations.pending(conn, s.session_id)
    awaiting_use_quantity = s.state.pop("pending_use_quantity", None)
    # deterministic yes / cancel while something is pending (the model never decides that a change is confirmed)
    if pend and plain_affirmation(text):
        if auto_listening:
            return _error(s, "EXPLICIT_CONFIRMATION_REQUIRED", "변경하려면 화면의 확인 버튼을 눌러 주세요.")
        if confirmation_id and confirmation_id != pend["id"]:
            return _error(s, confirmations.NOT_PENDING, "화면의 확인 요청이 바뀌었습니다. 새 내용을 확인해 주세요.")
        return _apply_confirm(conn, settings, s, t, pend["id"])
    if (pend or s.state.get("pending_action") or awaiting_use_quantity or s.state.get("meal_reference_choice")) and plain_cancel(text):
        ids = confirmations.cancel(conn, s.session_id)
        s.state.pop("pending_action", None)
        s.state.pop("meal_reference_choice", None)
        t.tools.append({"name": "cancel", "status": "cancelled"})
        return _response(s, [Outcome("cancelled", message="취소했습니다. 변경된 데이터는 없습니다.", data={"cancelled": ids})])
    if not pend and plain_affirmation(text):
        return _response(s, [Outcome("clarify", message="확인할 작업이 없습니다. 무엇을 도와드릴까요?",
                                     clarification={"question": "무엇을 도와드릴까요?", "options": []})])
    if awaiting_use_quantity and not pend and image is None:
        quantity = quantity_reply(text)
        if quantity is not None and 1 <= quantity <= 1000:
            ctx = ToolContext(conn=conn, settings=settings, session=s, utterance=text)
            call = ToolCall(t.request_id, "inventory_prepare_use_stock",
                            {"product_id": awaiting_use_quantity, "quantity": quantity})
            outcome, _ = _run_tool(ctx, t, call, [])
            if outcome is not None:
                return _response(s, [outcome])
    if not pend and image is None and s.state.get("meal_reference_choice"):
        outcome = select_nutrition_reference(ToolContext(conn=conn, settings=settings, session=s, utterance=text))
        if outcome is not None:
            t.tools.append({"name": "meal.reference_choice", "status": outcome.kind})
            return _response(s, [outcome])
    if not pend and image is None and (drug_info.find(text) or (drug_info.is_recommendation_request(text) and "약" in text)):
        # registered medicine named (or a symptom -> medicine/dose request): answered from MFDS permit data in code,
        # with its source, so the answer never depends on the model choosing the tool
        ctx = ToolContext(conn=conn, settings=settings, session=s, utterance=text)
        outcome, _ = _run_tool(ctx, t, ToolCall(t.request_id, "drug_lookup_permit",
                                                {"product_name": text[:60], "question": text[:200]}), [])
        if outcome is not None:
            return _response(s, [outcome])
    try:
        provider = build_agent_provider(settings)
    except LLMError as exc:
        t.provider = settings.llm_provider
        return _rules_fallback(conn, settings, s, t, text, exc) or _error(
            s, f"LLM_{exc.kind.upper()}", LLM_MESSAGES.get(exc.kind, exc.message))
    t.provider, t.model, t.live = provider.name, provider.model, provider.capabilities.live
    if not provider.capabilities.tool_calling:
        return _error(s, "LLM_TOOLS_UNSUPPORTED", "설정된 모델이 도구 호출을 지원하지 않아 에이전트를 실행할 수 없습니다.")
    now = _now(settings)
    safe_text, _masked = redact(text)
    system = prompts.SYSTEM + "\n\n" + prompts.context_block(conn, s, pend, now.date().isoformat(),
                                                             "월화수목금토일"[now.weekday()] + "요일")
    messages = [Message(role="user" if h["role"] == "user" else "assistant", text=redact(h["text"])[0]) for h in s.history]
    images = [ImagePart(image.mime_type, image.to_clean_jpeg(85))] if image is not None else []
    messages.append(Message(role="user", text=safe_text, images=images))
    ctx = ToolContext(conn=conn, settings=settings, session=s, utterance=text, provider=provider, images=images, now=now,
                      input_method="typed_hud" if input_type == "text" else "device_stt")
    specs = registry().specs()
    outcomes: list[Outcome] = []
    for round_no in range(settings.llm_max_tool_rounds):
        try:
            resp = provider.chat(system, messages, specs)
        except LLMError as exc:
            t.tools.append({"name": "llm", "status": f"error:{exc.kind}"})
            if outcomes:  # earlier rounds produced real results: show them, say the model stopped
                r = _response(s, outcomes)
                r["warning"] = "LLM_" + exc.kind.upper()
                return r
            return _rules_fallback(conn, settings, s, t, text, exc) or _error(
                s, f"LLM_{exc.kind.upper()}", LLM_MESSAGES.get(exc.kind, exc.message), exc.retryable)
        finally:
            for sub in ctx.sub_calls:
                t.add_llm(sub)
            ctx.sub_calls.clear()
        t.add_llm(resp)
        if not resp.tool_calls:
            reply = resp.text or "다시 말씀해 주세요."
            if any(c in reply for c in _COMPLETION_CLAIM):
                # the model may not claim a change: changes are reported only from confirmation results
                t.tools.append({"name": "guard", "status": "unsupported_completion_claim_replaced"})
                reply = "실제로 처리된 작업은 없습니다. 원하시는 작업을 다시 말씀해 주세요."
            shown = [o for o in outcomes if o.kind == "data" and o.terminal and o.message]
            r = _response(s, shown)
            r["message"] = " ".join([o.message for o in shown] + [reply]).strip()
            return r
        round_outcomes, results, mutated = [], [], []
        for call in resp.tool_calls[:4]:
            out, content = _run_tool(ctx, t, call, mutated)
            for sub in ctx.sub_calls:
                t.add_llm(sub)
            ctx.sub_calls.clear()
            results.append((call, content))
            if out is not None:
                round_outcomes.append(out)
        outcomes += round_outcomes
        has_stop = any(o.kind != "data" for o in round_outcomes)  # question / confirmation / camera / error / cancel
        all_final = len(round_outcomes) == len(results) and all(o.terminal for o in round_outcomes)
        if has_stop or all_final:
            return _response(s, outcomes)
        if round_no == settings.llm_max_tool_rounds - 1:
            break
        messages.append(Message(role="assistant", text=resp.text, tool_calls=resp.tool_calls,
                                provider_state=resp.provider_state))
        messages.append(Message(role="tool", tool_results=[ToolResult(c.id, c.name, _redact_obj(content)) for c, content in results]))
    if outcomes:
        terminal = [o for o in outcomes if o.kind != "data" or o.terminal]
        if terminal:
            return _response(s, terminal)
    return _error(s, "AGENT_TOOL_LIMIT", "요청을 처리하지 못했습니다 (AI 도구 호출 한도 초과). 더 구체적으로 말씀해 주세요.")


# ------------------------------------------------------------------ media
def media_turn(conn, settings, session_id: str, purpose: str, *, action_id: str | None, code: str | None, image,
               request_id: str | None) -> dict[str, Any]:
    if purpose not in media.PURPOSES:
        raise ApiError(422, "UNKNOWN_PURPOSE", f"purpose must be one of {', '.join(media.PURPOSES)}")
    with _lock(session_id):
        s = sessions.load(conn, session_id, settings.agent_session_ttl_minutes)
        t = Turn("media", session_id, request_id, purpose, 0)
        prev = _start(conn, t)
        if prev:
            return prev
        pa = s.state.get("pending_action")
        if pa and action_id and pa.get("action_id") != action_id:
            resp = _error(s, "ACTION_MISMATCH", "다른 촬영 요청의 결과입니다. 다시 요청해 주세요.")
        else:
            try:
                out = media.handle(conn, settings, s, purpose, code=code, image=image)
            except ApiError as exc:
                out = Outcome("error", message=f"이미지 처리 실패: {exc.message}", error_code=exc.code)
            t.tools.append({"name": f"media.{purpose}", "status": out.kind if not out.error_code else f"{out.kind}:{out.error_code}"})
            resp = _response(s, [out])
        s.remember("user", f"(촬영: {purpose})")
        s.remember("assistant", resp["message"])
        sessions.save(conn, s, settings.agent_session_ttl_minutes, settings.agent_history_turns)
        return _finish(conn, t, resp)


def session_view(conn, settings, session_id: str) -> dict[str, Any]:
    s = sessions.load(conn, session_id, settings.agent_session_ttl_minutes)
    p = confirmations.pending(conn, session_id)
    return {**s.public(), "exists": not s.created, "pending_confirmation": p and {k: p[k] for k in ("id", "action", "summary", "expires_at")}}
