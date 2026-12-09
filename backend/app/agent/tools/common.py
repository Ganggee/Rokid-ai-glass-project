"""Cross-task tools: ask the person a question, cancel pending work."""
from __future__ import annotations

from typing import Any

from .. import confirmations
from .inventory import remember_quantity_question
from .registry import Outcome, Registry, Tool, ToolContext


def ask_user(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    opts = [{"label": o, "value": o} for o in (a.get("options") or [])][:5]
    if not opts:
        remember_quantity_question(ctx, a["question"])
    return Outcome("clarify", message=a["question"], clarification={"question": a["question"], "options": opts})


def cancel_pending(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    ids = confirmations.cancel(ctx.conn, ctx.session.session_id)
    had_action = ctx.session.state.pop("pending_action", None) is not None
    if ids or had_action:
        return Outcome("cancelled", message="취소했습니다. 변경된 데이터는 없습니다.", data={"cancelled": ids})
    # nothing was pending (e.g. a negation like "안 썼어" routed here): report a plain no-op, not a cancellation
    return Outcome("data", message="진행 중인 작업이 없습니다. 변경된 데이터는 없습니다.", data={"cancelled": []})


def register(reg: Registry) -> None:
    reg.add(Tool("agent.ask_user", "Ask the person ONE short question when required information is missing or the "
                 "request is ambiguous (which product, how many, which meal ...). Do not guess instead.",
                 {"type": "object", "properties": {
                     "question": {"type": "string", "minLength": 1, "maxLength": 120},
                     "options": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 40}}},
                  "required": ["question"]}, ask_user, "agent"))
    reg.add(Tool("agent.cancel_pending", "Cancel the pending confirmation / camera request ('취소', '하지 마'). "
                 "Never changes data.", {"type": "object", "properties": {}}, cancel_pending, "agent"))
