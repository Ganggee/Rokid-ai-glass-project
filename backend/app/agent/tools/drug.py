"""Drug permit lookup (MFDS 허가정보) for registered products. Read-only; never chooses a medicine or a dose."""
from __future__ import annotations

from typing import Any

from ...services import drug_info
from .registry import Outcome, Registry, Tool, ToolContext


def lookup(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    ctx.session.state["domain"] = "drug"
    text = " ".join(x for x in (a.get("product_name") or "", a.get("question") or "", ctx.utterance or "") if x)
    r = drug_info.answer(text)
    data = {"drug": r["drug"], "drug_status": r["status"]}
    if r["drug"]:
        ctx.session.state["last_drug"] = {"item_seq": r["drug"]["item_seq"], "product_name": r["drug"]["product_name"]}
    return Outcome("data", message=r["message"], data=data,
                   for_model={"status": r["status"], "message": r["message"]})


def register(reg: Registry) -> None:
    reg.add(Tool("drug.lookup_permit", "Look up the MFDS drug permit information (제품명, 업체, 주성분·함량, 허가 효능·효과) "
                 "of a registered medicine named by the person, e.g. '스티렌정 성분 알려줘'. Read-only. Never recommend a "
                 "medicine from symptoms and never give a dose; this tool refuses those.",
                 {"type": "object", "properties": {
                     "product_name": {"type": "string", "minLength": 1, "maxLength": 60},
                     "question": {"type": "string", "maxLength": 200}}, "required": ["product_name"]},
                 lookup, "drug"))
