"""TASK 3 manual tools. Answers come ONLY from guide_answer.ask (approved/indexed manuals, BM25 search, verbatim
steps with document/version/page, safety notes copied verbatim, medical questions refused). The agent shows that
result as is; manual text is not sent back to the agent model (and reaches an external model only through
guide_answer's own GUIDE_LLM_* path, which requires GUIDE_LLM_EXTERNAL_ALLOWED=true).
"""
from __future__ import annotations

from typing import Any

from ...services import guide_answer
from ...services import guide_search as gs
from .registry import Outcome, Registry, Tool, ToolContext


def _cite(c: dict[str, Any]) -> str:
    return f"{c['title']} v{c['version']} p.{c['page']}"


def answer_question(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    st = ctx.session.state
    st["domain"] = "guide"
    product_id = a.get("product_id") or (st.get("last_guide") or {}).get("product_id")
    question = a["question"]
    res = guide_answer.ask(ctx.conn, ctx.settings, question, product_id=product_id, use_llm=True)
    prod = res.get("product") or {}
    data = {"reason": res["reason"], "answerable": res["answerable"], "mode": res["mode"], "product": prod or None,
            "citations": [{k: c[k] for k in ("document_id", "title", "version", "page")} for c in res["citations"]],
            "steps": [{"order": s["order"], "body": s["body"], "cite": _cite(s["citations"][0]) if s["citations"] else ""}
                      for s in res["steps"]],
            "safety_notes": [n["text"] for n in res["safety_notes"]], "warnings": res["warnings"],
            "is_demo": res["is_demo"], "verified_manual": res["verified_manual"], "disclaimer": res["disclaimer"]}
    if not res["answerable"] and res["reason"] == "scope_overview":
        # broad question: keep the product for the follow-up and offer the topics the registered document covers
        st["last_guide"] = {"product_id": prod.get("product_id"), "product_name": prod.get("name"),
                            "question": question[:200], "steps": [], "safety_notes": []}
        data["topics"] = [{k: tp[k] for k in ("section", "title", "version", "page")} for tp in res["topics"]]
        cite = res["topics"][0]
        msg = res["answer"] + f" (출처: {cite['title']} v{cite['version']})"
        return Outcome("clarify", message=msg, data=data, clarification={
            "question": res["answer"], "options": [{"label": tp["section"][:40], "value": tp["section"][:40]}
                                                   for tp in res["topics"][:4]]})
    if not res["answerable"]:
        if res["reason"] in ("product_required", "product_ambiguous", "model_ambiguous") and res["product_candidates"]:
            return Outcome("clarify", message=res["answer"], data=data, clarification={
                "question": res["answer"], "options": [{"label": p["name"], "value": p["product_id"]}
                                                       for p in res["product_candidates"][:5]]})
        return Outcome("data", message=res["answer"], data=data)
    st["last_guide"] = {"product_id": prod.get("product_id"), "product_name": prod.get("name"), "question": question[:200],
                        "steps": data["steps"], "safety_notes": data["safety_notes"][:3]}
    lines = [f"{s['order']}. {s['body']}" for s in data["steps"][:3]]
    more = f" (총 {len(data['steps'])}단계)" if len(data["steps"]) > 3 else ""
    msg = (res["answer"] + " " + " ".join(lines) + more).strip()
    if data["safety_notes"]:
        msg += " [주의] " + data["safety_notes"][0]
    if res["citations"]:
        msg += f" (출처: {_cite(res['citations'][0])}{', DEMO 문서' if res['is_demo'] else ''})"
    return Outcome("data", message=msg, data=data)


def get_step(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    g = ctx.session.state.get("last_guide")
    if not g or not g.get("steps"):
        return Outcome("clarify", message="이전에 안내한 매뉴얼 단계가 없습니다. 어떤 제품의 무엇을 알려드릴까요?",
                       error_code="NO_PREVIOUS_GUIDE", clarification={"question": "어떤 제품의 사용법인가요?", "options": []})
    n = a["step_number"]
    steps = g["steps"]
    if n > len(steps):
        return Outcome("data", message=f"안내한 절차는 {len(steps)}단계까지입니다. {n}단계는 매뉴얼에서 확인되지 않습니다.",
                       data={"steps_total": len(steps)})
    s = steps[n - 1]
    return Outcome("data", message=f"{g.get('product_name') or ''} {n}단계: {s['body']} (출처: {s['cite']})".strip(),
                   data={"step": s, "steps_total": len(steps)})


def register(reg: Registry) -> None:
    ids = [p["product_id"] for p in gs.CATALOG]
    names = ", ".join(f"{p['product_id']}={p['name']}" for p in gs.CATALOG)
    reg.add(Tool("guide.answer_question", "Answer a device usage / troubleshooting / precaution question ONLY from the "
                 "registered approved manuals (returns verbatim steps with page citations). Use for 사용법, 연결 방법, "
                 "주의사항, 교체 방법. Do not answer device usage from your own knowledge. Manual products: " + names,
                 {"type": "object", "properties": {
                     "question": {"type": "string", "minLength": 1, "maxLength": 300,
                                  "description": "the person's question; resolve '그 제품' from context"},
                     "product_id": {"type": "string", "enum": ids}}, "required": ["question"]},
                 answer_question, "guide"))
    reg.add(Tool("guide.get_step", "Repeat one step of the manual procedure that was just shown "
                 "('세 번째 단계 다시', '다음 단계').",
                 {"type": "object", "properties": {"step_number": {"type": "integer", "minimum": 1, "maximum": 20}},
                  "required": ["step_number"]}, get_step, "guide"))
