"""LLM Agent API (Bearer token like every /api/v1 route).

Business outcomes (needs confirmation, question, camera request, refusal, model error) are HTTP 200 with
``status`` in: success | clarification_required | confirmation_required | action_required | cancelled | error.
HTTP errors are for the request itself: 401 token, 409 same request_id still running, 413/415/422 bad input.
"""
from __future__ import annotations

import base64
import binascii
import json
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .. import errors
from ..agent import orchestrator
from ..agent.llm.factory import provider_status
from ..agent.session import check_session_id
from ..agent.tools import registry
from ..config import Settings
from ..deps import get_conn, get_settings, require_token
from ..errors import ApiError
from ..schemas import ErrorResponse
from ..services.image_io import validate_image_bytes

router = APIRouter(prefix="/api/v1/agent", tags=["agent"], dependencies=[Depends(require_token)],
                   responses={401: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}})

_ID = r"^[A-Za-z0-9_.:-]{4,64}$"


class ChatIn(BaseModel):
    session_id: str = Field(pattern=_ID)
    request_id: Optional[str] = Field(default=None, pattern=_ID)
    input_type: Literal["voice", "text"] = "voice"
    message: str = Field(default="", max_length=1000)
    # what the glasses' SpeechRecognition reported, so "no speech" is never shown as "AI did not understand"
    stt_status: Literal["ok", "empty", "error", "unavailable", "timeout"] = "ok"
    stt_error: Optional[str] = Field(default=None, max_length=60)
    confirmation_id: Optional[str] = Field(default=None, max_length=64, description="confirmation shown on the HUD, if any")
    auto_listening: bool = Field(default=False, description="automatic follow-up speech may not confirm a data change")


class ConfirmIn(BaseModel):
    session_id: str = Field(pattern=_ID)
    confirmation_id: str = Field(min_length=8, max_length=64)
    request_id: Optional[str] = Field(default=None, pattern=_ID)


class CancelIn(BaseModel):
    session_id: str = Field(pattern=_ID)
    confirmation_id: Optional[str] = Field(default=None, max_length=64)
    request_id: Optional[str] = Field(default=None, pattern=_ID)


_STT = {"empty": ("STT_EMPTY", "음성이 인식되지 않았습니다 (빈 결과). 조금 더 크게 다시 말씀해 주세요."),
        "error": ("STT_ERROR", "음성 인식 오류입니다. 다시 시도하세요."),
        "timeout": ("STT_TIMEOUT", "음성 입력 시간이 초과되었습니다. 다시 말씀해 주세요."),
        "unavailable": ("STT_UNAVAILABLE", "이 기기에서 음성 인식을 사용할 수 없습니다. 터치 메뉴를 사용하세요.")}


@router.post("/chat")
def chat(body: ChatIn, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """One user utterance (STT text as recognised, or typed). The model chooses tools; changes need /confirm."""
    if body.stt_status != "ok" or (body.input_type == "voice" and not body.message.strip()):
        code, msg = _STT.get(body.stt_status, _STT["empty"])
        t = orchestrator.Turn("chat", body.session_id, body.request_id, "voice", 0)
        prev = orchestrator._start(conn, t)
        if prev:
            return prev
        from ..agent import session as sessions

        s = sessions.load(conn, body.session_id, settings.agent_session_ttl_minutes)
        resp = orchestrator._error(s, code, msg + (f" ({body.stt_error})" if body.stt_error else ""), retryable=True)
        return orchestrator._finish(conn, t, resp)
    return orchestrator.chat(conn, settings, body.session_id, body.message, request_id=body.request_id,
                             input_type=body.input_type, confirmation_id=body.confirmation_id, auto_listening=body.auto_listening)


@router.post("/media", openapi_extra={"requestBody": {"content": {
    "multipart/form-data": {"schema": {"type": "object", "properties": {
        "session_id": {"type": "string"}, "purpose": {"type": "string"}, "action_id": {"type": "string"},
        "request_id": {"type": "string"}, "code": {"type": "string"}, "file": {"type": "string", "format": "binary"}}}},
    "application/json": {"schema": {"type": "object", "properties": {
        "session_id": {"type": "string"}, "purpose": {"type": "string"}, "action_id": {"type": "string"},
        "request_id": {"type": "string"}, "code": {"type": "string"}, "image_base64": {"type": "string"},
        "mime_type": {"type": "string"}}}}}}})
async def media(request: Request, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Camera result for an action_required response: purpose inventory_qr | product_photo | meal_before |
    meal_after | worklog_photo. For QR, send the on-device decoded ``code`` when available, else the photo."""
    ctype = (request.headers.get("content-type") or "").lower()
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > settings.max_upload_bytes * 1.4 + 8192:
        raise ApiError(413, errors.PAYLOAD_TOO_LARGE, "Request body too large")
    fields: dict = {}
    data = None
    if ctype.startswith(("multipart/form-data", "application/x-www-form-urlencoded")):
        form = await request.form()
        fields = {k: str(form.get(k) or "") for k in ("session_id", "purpose", "action_id", "request_id", "code")}
        up = form.get("file")
        if up is not None and hasattr(up, "read"):
            data = await up.read()
    elif ctype.startswith("application/json"):
        try:
            payload = json.loads(await request.body())
            fields = {k: str(payload.get(k) or "") for k in ("session_id", "purpose", "action_id", "request_id", "code")}
            if payload.get("image_base64"):
                data = base64.b64decode(payload["image_base64"], validate=True)
        except (ValueError, TypeError, binascii.Error, AttributeError):
            raise ApiError(422, errors.VALIDATION_ERROR, "JSON body is invalid or image_base64 is not base64")
    else:
        raise ApiError(415, errors.UNSUPPORTED_MEDIA_TYPE, "Send multipart/form-data or JSON")
    check_session_id(fields.get("session_id", ""))
    image = validate_image_bytes(data, settings.max_upload_bytes) if data else None
    code = (fields.get("code") or "").strip()[:500] or None
    if image is None and not code:
        raise ApiError(422, "IMAGE_REQUIRED", "Send a photo (file / image_base64) or a decoded code")
    return orchestrator.media_turn(conn, settings, fields["session_id"], fields.get("purpose", ""),
                                   action_id=fields.get("action_id") or None, code=code, image=image,
                                   request_id=fields.get("request_id") or None)


@router.post("/confirm")
def confirm(body: ConfirmIn, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Run the confirmed change once (server re-checks stock etc.). A repeat returns the first result (replayed)."""
    return orchestrator.confirm(conn, settings, body.session_id, body.confirmation_id, body.request_id)


@router.post("/cancel")
def cancel(body: CancelIn, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    return orchestrator.cancel(conn, settings, body.session_id, body.confirmation_id, body.request_id)


@router.get("/session/{session_id}")
def session(session_id: str, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    check_session_id(session_id)
    return orchestrator.session_view(conn, settings, session_id)


@router.get("/status")
def status(settings: Settings = Depends(get_settings)):
    """Which provider/model the agent and the feature tools use (never the key), and the tool list."""
    from ..services import food_vision, guide_answer, vision_product, worklog_llm

    return {"agent": provider_status(settings),
            "features": {"product_photo": vision_product.status(settings), "food_photo": food_vision.status(settings),
                         "worklog_tidy": worklog_llm.status(settings), "manual_answer": guide_answer.llm_status(settings)},
            "tools": [{"name": t.name, "model_name": t.model_name, "domain": t.domain, "prepares_change": t.mutates}
                      for t in registry().all()],
            "limits": {"max_tool_rounds": settings.llm_max_tool_rounds, "confirmation_ttl_seconds":
                       settings.agent_confirmation_ttl_seconds, "session_ttl_minutes": settings.agent_session_ttl_minutes,
                       "max_use_quantity": settings.agent_max_use_quantity, "rules_fallback": settings.agent_rules_fallback}}
