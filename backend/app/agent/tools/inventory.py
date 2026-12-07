"""TASK 1 inventory tools. Every tool wraps an existing service (inventory_service / inventory_ops); the stock change
itself is inventory_service.use_stock (BEGIN IMMEDIATE, idempotency, never negative) run by the confirmation
executor below - never by a tool.
"""
from __future__ import annotations

import uuid
from typing import Any

from ... import errors
from ...services import inventory_ops as ops
from ...services import inventory_service as inv
from .. import confirmations
from ..grounding import looks_like_question, mentioned_quantities, negated_use, says_use
from .registry import Outcome, Registry, Tool, ToolContext


def _short(p: dict[str, Any]) -> dict[str, Any]:
    return {"product_id": p["product_id"], "product_name": p["product_name"], "stock_qty": p["stock_qty"],
            "unit": p["unit"], "is_demo": bool(p.get("is_demo"))}


def _name(p: dict[str, Any]) -> str:
    name = p["product_name"]
    return name + (" (DEMO)" if p.get("is_demo") and "DEMO" not in name.upper() else "")


def _unit(p: dict[str, Any]) -> str:
    return "개" if (p.get("unit") or "").lower() in ("ea", "pcs", "개", "") else p["unit"]


def _lookup(ctx: ToolContext, product_id: str | None, query: str | None) -> tuple[dict | None, list[dict]]:
    """Exact product_id first; otherwise text matching over aliases (existing matcher). -> (product, candidates)"""
    if product_id:
        row = ctx.conn.execute("SELECT * FROM products WHERE product_id = ? OR lower(product_id) = lower(?)",
                               (product_id, product_id)).fetchone()
        if row is not None:
            return inv._product(row), []
        query = query or product_id
    if not query:
        return None, []
    matches = inv.match_products_by_text(ctx.conn, query, limit=3)
    if len(matches) == 1 or (matches and matches[0]["score"] >= 1.0 and
                             (len(matches) == 1 or matches[1]["score"] < matches[0]["score"] - 0.02)):
        return matches[0]["product"], []
    return None, [m["product"] for m in matches]


def _remember(ctx: ToolContext, p: dict[str, Any]) -> None:
    ctx.session.state["last_product"] = _short(p)
    ctx.session.state["domain"] = "inventory"


def _options(products: list[dict]) -> list[dict[str, str]]:
    return [{"label": _name(p), "value": p["product_id"]} for p in products[:5]]


def _grounded_products(ctx: ToolContext) -> set[str]:
    """Products the person referred to: named in this utterance, the last product discussed, the last candidate
    list (photo / ambiguity), or the product of a pending confirmation (for corrections)."""
    ids = {m["product"]["product_id"] for m in inv.match_products_by_text(ctx.conn, ctx.utterance, limit=3)}
    st = ctx.session.state
    if st.get("last_product"):
        ids.add(st["last_product"]["product_id"])
    ids.update(c["product_id"] for c in st.get("last_candidates") or [])
    pend = confirmations.pending(ctx.conn, ctx.session.session_id)
    if pend and pend["action"] == "inventory.use_stock":
        ids.add(pend["payload"]["product_id"])
    return ids


# ------------------------------------------------------------------ handlers
def search_product(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    q = a["query"]
    found = {m["product"]["product_id"]: m["product"] for m in inv.match_products_by_text(ctx.conn, q, limit=5)}
    for p in inv.search_products(ctx.conn, q, limit=5):
        found.setdefault(p["product_id"], p)
    items = [_short(p) for p in list(found.values())[:5]]
    if len(items) > 1:
        ctx.session.state["last_candidates"] = items
    return Outcome("data", data={"products": items, "count": len(items)}, terminal=False,
                   message="" if items else f"'{q}'와(과) 일치하는 등록 제품이 없습니다.")


def get_stock(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    p, cands = _lookup(ctx, a.get("product_id"), a.get("query"))
    if p is None:
        if cands:
            ctx.session.state["last_candidates"] = [_short(c) for c in cands]
            return Outcome("clarify", message="어느 제품인가요? " + ", ".join(_name(c) for c in cands[:3]),
                           clarification={"question": "어느 제품인가요?", "options": _options(cands)})
        return Outcome("error", error_code="PRODUCT_NOT_FOUND",
                       message="등록된 제품에서 찾지 못했습니다. 제품명을 다시 말씀하시거나 QR을 촬영해 주세요.")
    st = ops.product_status(ctx.conn, p["product_id"], ctx.settings.expiry_warning_days)
    _remember(ctx, st["product"])
    pr = st["product"]
    msg = f"{_name(pr)} 재고는 {pr['stock_qty']}{_unit(pr)}입니다."
    if st["low_stock"]:
        msg += f" 재고 부족 기준({st['low_stock_threshold']}) 이하입니다."
    exp = st["expiry"]
    if exp["status"] in ("expired", "expiring_soon"):
        left = "만료" if exp["status"] == "expired" else str(exp["days_left"]) + "일 남음"
        msg += f" 유효기간 {exp['expiration_date']} ({left})."
    return Outcome("data", message=msg, data={"product": _short(pr), "low_stock": st["low_stock"], "expiry": exp,
                                              "location": pr.get("location"), "lot_no": pr.get("lot_no")})


def get_alerts(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    al = ops.alerts(ctx.conn, ctx.settings.expiry_warning_days)
    parts = []
    if al["low_stock"]:
        parts.append("재고 부족: " + ", ".join(f"{x['product_name']} {x['stock_qty']}" for x in al["low_stock"][:3]))
    if al["expiry"]:
        parts.append("유효기간 임박/만료: " + ", ".join(f"{x['product_name']} {x['expiration_date']}" for x in al["expiry"][:3]))
    msg = " / ".join(parts) or f"재고 부족이나 {al['warning_days']}일 이내 유효기간 임박 제품이 없습니다."
    return Outcome("data", message=msg, data={"low_stock": al["low_stock"][:5], "expiry": al["expiry"][:5]})


def _capture(ctx: ToolContext, purpose: str, mode: str, hint: str) -> Outcome:
    action = {"type": "capture_image", "purpose": purpose, "action_id": uuid.uuid4().hex[:16], "camera_mode": mode,
              "hint": hint}
    ctx.session.state["pending_action"] = action
    return Outcome("action", message=hint, action=action)


def scan_qr(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    ctx.session.state["domain"] = "inventory"
    return _capture(ctx, "inventory_qr", "wide", "QR/바코드를 화면 중앙에 맞추고 촬영하세요.")


def identify_photo(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    ctx.session.state["domain"] = "inventory"
    return _capture(ctx, "product_photo", "telephoto", "제품 라벨이 잘 보이게 촬영하세요.")


def prepare_use_stock(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    s = ctx.settings
    text = ctx.utterance
    # 1) the person said they did NOT use it, or only asked -> never a use request
    if negated_use(text):
        return Outcome("clarify", message="사용하지 않았다고 이해했습니다. 재고는 변경하지 않습니다.",
                       clarification={"question": "사용한 제품이 있으면 제품과 수량을 말씀해 주세요.", "options": []},
                       error_code="NEGATED_USE")
    if looks_like_question(text) and not says_use(text):
        return Outcome("clarify", message="재고 확인 요청으로 이해했습니다. 사용 처리하려면 수량과 함께 말씀해 주세요.",
                       clarification={"question": "사용 처리할 수량을 말씀해 주세요.", "options": []},
                       error_code="QUERY_NOT_USE")
    # 2) product must exist and be one the person referred to
    p, cands = _lookup(ctx, a.get("product_id"), None)
    if p is None:
        if cands:
            ctx.session.state["last_candidates"] = [_short(c) for c in cands]
        return Outcome("clarify", message="어느 제품을 사용 처리할까요?", error_code="PRODUCT_NOT_FOUND",
                       clarification={"question": "어느 제품을 사용 처리할까요?", "options": _options(cands)})
    grounded = _grounded_products(ctx)
    if p["product_id"] not in grounded:
        return Outcome("clarify", message=f"{_name(p)}이(가) 맞나요? 제품명을 말씀해 주세요.", error_code="PRODUCT_NOT_GROUNDED",
                       clarification={"question": "어느 제품을 사용 처리할까요?", "options": _options([p])})
    # 3) quantity: whole number the person actually said (NW400's 400 is not a quantity), within the business range
    q = a.get("quantity")
    said = mentioned_quantities(text)
    if q is None or q not in said:
        _remember(ctx, p)
        return Outcome("clarify", message=f"{_name(p)}을(를) 몇 {_unit(p)} 사용 처리할까요?", error_code="QUANTITY_REQUIRED",
                       clarification={"question": f"{_name(p)} 몇 {_unit(p)}?", "options": []})
    if q < 1 or q > s.agent_max_use_quantity:
        return Outcome("error", error_code="QUANTITY_OUT_OF_RANGE",
                       message=f"수량은 1~{s.agent_max_use_quantity} 사이의 정수만 처리합니다.")
    if q > p["stock_qty"]:
        _remember(ctx, p)
        return Outcome("error", error_code=errors.INSUFFICIENT_STOCK,
                       message=f"재고가 부족합니다. {_name(p)} 현재 {p['stock_qty']}{_unit(p)}, 요청 {q}{_unit(p)}.")
    # 4) frozen proposal; executed only by /agent/confirm (or a bare "yes" while it is pending)
    summary = f"{_name(p)} {q}{_unit(p)} 사용 처리 (재고 {p['stock_qty']} → {p['stock_qty'] - q})"
    payload = {"product_id": p["product_id"], "product_name": p["product_name"], "quantity": q,
               "stock_at_prepare": p["stock_qty"], "unit": p["unit"], "is_demo": bool(p.get("is_demo"))}
    c = confirmations.create(ctx.conn, ctx.session.session_id, "inventory.use_stock", payload, summary,
                             s.agent_confirmation_ttl_seconds)
    _remember(ctx, p)
    return Outcome("confirm", message=f"{_name(p)} {q}{_unit(p)}를 사용 처리할까요?",
                   confirmation={"id": c["id"], "action": "inventory_use_stock", "summary": summary,
                                 "expires_at": c["expires_at"], "product_id": p["product_id"], "quantity": q})


@confirmations.executor("inventory.use_stock")
def _exec_use(conn, settings, payload: dict[str, Any], key: str) -> dict[str, Any]:
    r = inv.use_stock(conn, product_id=payload["product_id"], quantity=int(payload["quantity"]), idempotency_key=key,
                      confirmed=True, source="agent", note="agent confirmation")
    p, tx = r["product"], r["transaction"]
    return {"kind": "inventory_use", "product_id": p["product_id"], "product_name": p["product_name"],
            "quantity": payload["quantity"], "stock_before": tx["stock_before"], "stock_after": tx["stock_after"],
            "transaction_id": tx["id"], "replayed": r["replayed"], "is_demo": bool(p.get("is_demo")),
            "message": f"{p['product_name']} {payload['quantity']}개 사용 처리 완료. 남은 재고 {tx['stock_after']}개 "
                       f"(서버 DB 기록 #{tx['id']})."}


def register(reg: Registry) -> None:
    pid = {"type": "string", "maxLength": 80, "description": "product_id from the catalog or a previous tool result"}
    reg.add(Tool("inventory.search_product", "Find registered inventory products by name, alias or code text. "
                 "Use when the product is unclear; returns product_id candidates.",
                 {"type": "object", "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 80}},
                  "required": ["query"]}, search_product, "inventory"))
    reg.add(Tool("inventory.get_stock", "Current stock, low-stock flag and expiry of ONE product. Read only. "
                 "Use for any stock question (how many, 남았어, 재고 알려줘).",
                 {"type": "object", "properties": {"product_id": pid,
                                                   "query": {"type": "string", "maxLength": 80,
                                                             "description": "product words if no product_id is known"}}},
                 get_stock, "inventory"))
    reg.add(Tool("inventory.get_alerts", "Products with low stock or near/over expiry. Read only.",
                 {"type": "object", "properties": {}}, get_alerts, "inventory"))
    reg.add(Tool("inventory.scan_qr", "Ask the glasses to take a QR/barcode photo (the server cannot open the camera). "
                 "Use for 'QR 찍어줘', 'QR코드 촬영', '바코드 스캔'.",
                 {"type": "object", "properties": {}}, scan_qr, "inventory"))
    reg.add(Tool("inventory.identify_photo", "Ask the glasses to take a product photo to identify the product "
                 "('제품 촬영', '이거 무슨 제품이야?'). Result = candidates from the registered catalog only.",
                 {"type": "object", "properties": {}}, identify_photo, "inventory"))
    reg.add(Tool("inventory.prepare_use_stock", "PREPARE a stock use (decrement) for the person to confirm. Does NOT change "
                 "stock. Call only when the person says they used/consumed items AND said how many. Never for questions, "
                 "negations ('안 썼어') or model numbers (NW400 is a model name, not 400 items). For a correction "
                 "('아니 하나만') call again with the corrected quantity.",
                 {"type": "object", "properties": {"product_id": pid,
                                                   "quantity": {"type": "integer", "minimum": 1, "maximum": 1000,
                                                                "description": "number of items the person said"}},
                  "required": ["product_id", "quantity"]}, prepare_use_stock, "inventory", mutates=True,
                 needs_confirmation=True))
