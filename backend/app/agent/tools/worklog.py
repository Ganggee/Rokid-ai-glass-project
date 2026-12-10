"""TASK 4 field work-log tools.

Reused: worklog_service (draft, transcript, photos, preview, idempotent confirm, revisions, retention),
worklog_parser (rules draft = base), worklog_llm.refine + ground() (every AI item must be grounded in the
transcript; planned work can never become 'completed'; place/assignee/date are never taken from the model).
New here: the agent's provider produces the structured JSON (schema-constrained) instead of a separate provider.
The transcript is the person's own words (this turn + earlier notes), never the model's paraphrase.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from ...errors import ApiError
from ...services import worklog_llm, worklog_service
from ...services.diary_parser import parse_date
from .. import confirmations
from ..grounding import compact, redact
from ..llm.base import LLMError
from .registry import Outcome, Registry, Tool, ToolContext

LLM_SCHEMA = {
    "type": "object",
    "properties": {
        "work_type": {"type": "string"},
        "product_candidates": {"type": "array", "items": {"type": "string"}},
        "observations": {"type": "array", "items": {"type": "string"}},
        "actions_completed": {"type": "array", "items": {"type": "string"}},
        "follow_up_actions": {"type": "array", "items": {"type": "string"}},
        "actions_unclear": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": ["observations", "actions_completed", "follow_up_actions", "actions_unclear"],
}
_DONE_WORDS = re.compile(r"(했|완료|끝냈|끝났|마쳤|처리했|전달했|교체했)")


def _wid(ctx: ToolContext) -> str | None:
    wid = ctx.session.state.get("worklog_id")
    if not wid:
        return None
    r = ctx.conn.execute("SELECT status FROM worklogs WHERE id = ?", (wid,)).fetchone()
    return wid if r is not None and r["status"] == "draft" else None


def _new_draft(ctx: ToolContext) -> str:
    d = worklog_service.create_draft(ctx.conn, ctx.settings, client_draft_id=f"agent:{ctx.session.session_id}:{uuid.uuid4().hex[:8]}")
    ctx.session.state["worklog_id"] = d["id"]
    ctx.session.state["domain"] = "worklog"
    return d["id"]


def _restructure(ctx: ToolContext, wid: str, pending_done: list[str] | None = None) -> Outcome:
    """rules base -> agent model JSON (schema) -> worklog_llm grounding -> confirmation of the resulting draft."""
    base = worklog_service.structure_preview(ctx.conn, ctx.settings, wid, mode="rules")["preview"]
    transcript = worklog_service.transcript_of(worklog_service._row(ctx.conn, wid))
    ai_note = None
    llm_text = None
    if ctx.provider is not None and getattr(ctx.provider.capabilities, "structured_output", False):
        # the rules preview quotes the transcript too: mask the whole prompt, not only the transcript
        safe, masked = redact(worklog_llm.user_prompt(transcript, base))
        try:
            data, resp = ctx.provider.generate_json(worklog_llm.SYSTEM, safe, LLM_SCHEMA)
            ctx.sub_calls.append(resp)
            llm_text = json.dumps(data, ensure_ascii=False)
        except LLMError as exc:
            ai_note = f"AI 정리 실패({exc.kind}) - 규칙 기반 초안입니다."
        if masked:
            ai_note = (ai_note or "") + f" 개인정보로 보이는 {masked}건은 가려서 AI에 보냈습니다."
    preview = (worklog_service.structure_preview(ctx.conn, ctx.settings, wid, mode="agent_llm", llm_text=llm_text)["preview"]
               if llm_text else base)
    if pending_done:
        moved = [x for x in preview["actions_unclear"] if x in pending_done]
        preview = {**preview, "actions_unclear": [x for x in preview["actions_unclear"] if x not in moved],
                   "actions_completed": list(preview["actions_completed"]) + moved}
        from ...services import worklog_parser

        preview = worklog_parser.derive(preview)
    ctx.session.state["worklog_preview_unclear"] = preview["actions_unclear"]
    missing = [f for f in preview.get("uncertain_fields", []) if f in ("장소", "담당자", "제품")]
    summary = f"{preview['work_date']} · {preview['summary']}"
    conf = confirmations.create(ctx.conn, ctx.session.session_id, "worklog.confirm",
                                {"worklog_id": wid, "structured": preview}, summary[:300],
                                ctx.settings.agent_confirmation_ttl_seconds)
    msg = "업무일지 초안: " + summary
    if missing:
        msg += f" (누락: {', '.join(missing)} - 말씀하시면 추가합니다)"
    if ai_note:
        msg += " " + ai_note.strip()
    msg += " 이대로 저장할까요?"
    return Outcome("confirm", message=msg, data={"worklog_id": wid, "preview": {
        k: preview.get(k) for k in ("work_date", "work_type", "product_candidates", "location", "assignee", "observations",
                                    "actions_completed", "follow_up_actions", "actions_unclear", "status",
                                    "uncertain_fields", "structure_source", "warnings", "photo_ids", "is_demo")}},
        confirmation={"id": conf["id"], "action": "worklog_confirm", "summary": summary[:300],
                      "expires_at": conf["expires_at"], "worklog_id": wid})


_COMMAND_WORDS = re.compile(r"업무\s*일지|현장\s*기록|일지|기록|작성|시작|정리|남겨|할게요?|할래|하자|해\s*줘|해\s*주세요|좀|오늘|"
                            r"점검한|내용|새로|부탁|work\s*log|new", re.I)


def _has_content(text: str) -> bool:
    return len(re.sub(r"[\s.,!?~'\"]", "", _COMMAND_WORDS.sub("", text or ""))) >= 2


def create_draft(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    if not _has_content(ctx.utterance):  # "업무일지 작성" / "현장 기록 시작" start a log but say nothing about the work
        return Outcome("clarify", message="업무 내용을 말씀해 주세요.", error_code="TRANSCRIPT_REQUIRED",
                       clarification={"question": "어떤 업무를 했나요?", "options": []})
    wid = _wid(ctx) or _new_draft(ctx)
    worklog_service.set_transcript(ctx.conn, wid, raw=ctx.utterance, edited=None, method=ctx.input_method)
    return _restructure(ctx, wid)


def add_note(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    wid = _wid(ctx)
    if wid is None:
        return create_draft(ctx, a)
    r = worklog_service._row(ctx.conn, wid)
    old = worklog_service.transcript_of(r)
    worklog_service.set_transcript(ctx.conn, wid, raw=r["raw_transcript"] or old, edited=(old + " " + ctx.utterance).strip(),
                                   method=ctx.input_method)
    return _restructure(ctx, wid)


def update_draft(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    wid = _wid(ctx)
    if wid is None:
        return Outcome("clarify", message="작성 중인 업무일지가 없습니다. 업무 내용을 먼저 말씀해 주세요.",
                       error_code="NO_DRAFT", clarification={"question": "어떤 업무를 했나요?", "options": []})
    said = compact(ctx.utterance)
    fields, rejected = {}, []
    for k_in, k_db in (("location", "location_text"), ("assignee", "assignee_text"), ("products", "products_text")):
        v = a.get(k_in)
        if v:
            if compact(v) in said:  # never a place/person/product the person did not say
                fields[k_db] = v
            else:
                rejected.append(k_in)
    if a.get("work_date") or re.search(r"날짜|작업일|업무일", ctx.utterance):
        spoken_date = parse_date(ctx.utterance, ctx.now.date())
        if spoken_date["status"] in ("ok", "out_of_range") and spoken_date["date"]:
            fields["work_date"] = spoken_date["date"]
        else:
            rejected.append("날짜")
    done = []
    if a.get("mark_done"):
        unclear = ctx.session.state.get("worklog_preview_unclear") or []
        if _DONE_WORDS.search(ctx.utterance):
            done = [x for x in a["mark_done"] if x in unclear]
        if len(done) != len(a["mark_done"]):
            rejected.append("mark_done")
    if fields:
        try:
            worklog_service.update_draft(ctx.conn, wid, fields)
        except ApiError as exc:
            return Outcome("error", error_code=exc.code, message=exc.message)
    out = _restructure(ctx, wid, pending_done=done)
    if rejected:
        out.message = f"말씀에 없는 값({', '.join(rejected)})은 반영하지 않았습니다. " + out.message
    return out


def get_history(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    spoken_date = parse_date(ctx.utterance, ctx.now.date())
    if spoken_date["status"] in ("ask", "future"):
        question = spoken_date["question"] or "어느 날짜의 저장된 업무일지를 볼까요?"
        return Outcome("clarify", message=question, clarification={"question": question, "options": []})
    day = spoken_date["date"] or ctx.now.date().isoformat()
    records = worklog_service.list_logs(ctx.conn, date_from=day, date_to=day,
                                        author_id=ctx.settings.worklog_author_id, limit=3)
    if not records:
        return Outcome("data", message=f"{day}에 저장된 업무일지가 없습니다.", data={"logs": []})
    logs = [{k: record[k] for k in ("id", "work_date", "summary", "record_status")} for record in records]
    return Outcome("data", message=f"{day} 업무일지: " + " / ".join(log["summary"] or "요약 없음" for log in logs),
                   data={"logs": logs})


def attach_photo(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    wid = _wid(ctx) or _new_draft(ctx)
    action = {"type": "capture_image", "purpose": "worklog_photo", "action_id": uuid.uuid4().hex[:16],
              "camera_mode": "default", "hint": "현장 사진을 촬영하세요. 사람 얼굴·환자 정보·문서가 보이지 않게 해 주세요.",
              "worklog_id": wid}
    ctx.session.state["pending_action"] = action
    return Outcome("action", message=action["hint"], action=action)


@confirmations.executor("worklog.confirm")
def _exec_confirm(conn, settings, payload: dict[str, Any], key: str) -> dict[str, Any]:
    r = worklog_service.confirm(conn, settings, payload["worklog_id"], idempotency_key=key, confirmed=True,
                                structured=payload["structured"])
    return {"kind": "worklog", "worklog_id": r["id"], "status": r["status"], "version": r["version"],
            "replayed": r.get("replayed", False),
            "message": f"업무일지를 저장했습니다 (서버 DB, 상태: {r.get('record_status') or r['status']})."}


def register(reg: Registry) -> None:
    reg.add(Tool("worklog.get_history", "Read confirmed work logs for the requested day ('어제 쓴 업무일지 보여줘'). "
                 "Read only; the server resolves the date from the person's words.",
                 {"type": "object", "properties": {}}, get_history, "worklog"))
    reg.add(Tool("worklog.create_draft", "Start a field work log from what the person just described (their own words "
                 "are the transcript). The server structures it (observations / done / planned / unclear) and asks the "
                 "person to confirm saving. Use for '오늘 점검한 내용 기록할게 ...', '업무일지 작성'.",
                 {"type": "object", "properties": {}}, create_draft, "worklog", mutates=True, needs_confirmation=True))
    reg.add(Tool("worklog.add_note", "Add the person's new sentence(s) to the work log being written (추가 내용).",
                 {"type": "object", "properties": {}}, add_note, "worklog", mutates=True, needs_confirmation=True))
    reg.add(Tool("worklog.update_draft", "Change fields of the draft ONLY with values the person just said: location, "
                 "assignee, products, work_date (YYYY-MM-DD), mark_done = items from 'completion unclear' the person "
                 "now says are done.",
                 {"type": "object", "properties": {
                     "location": {"type": "string", "maxLength": 80}, "assignee": {"type": "string", "maxLength": 40},
                     "products": {"type": "string", "maxLength": 120}, "work_date": {"type": "string", "maxLength": 10},
                     "mark_done": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 200}}}},
                 update_draft, "worklog", mutates=True, needs_confirmation=True))
    reg.add(Tool("worklog.attach_photo", "Ask the glasses to take a photo for the current work log (attached only; "
                 "not analysed unless asked).", {"type": "object", "properties": {}}, attach_photo, "worklog"))
