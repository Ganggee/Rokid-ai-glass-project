"""TASK 2 meal tools: diary drafts from natural language, history, before/after photo flow.

Reused: meal_diary.compute_item (nutrition ONLY from referenced tables, null + reason otherwise), meal_diary.create_log
/ from_session (idempotent save), meal_comparison (photos, 2D area ratio), meal_recognition (food-name candidates).
The model only names foods, amounts, meal and date; it never supplies kcal or nutrients.
"""
from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Any

from ...errors import ApiError
from ...services import meal_comparison, meal_diary, nutrition_lookup
from ...services.diary_parser import MEAL_KO, normalize_numerals, parse_date, parse_foods, parse_meal
from .. import confirmations
from ..grounding import compact, mentioned_quantities, planned_meal
from .registry import Outcome, Registry, Tool, ToolContext

_MEAL_WORDS = {"breakfast": ("아침", "조식", "모닝", "breakfast"), "lunch": ("점심", "중식", "런치", "lunch"),
               "dinner": ("저녁", "석식", "dinner", "저녘"), "snack": ("간식", "야식", "디저트", "snack", "후식")}
_FRACTIONS = {0.5: ("반", "절반", "half"), 0.25: ("4분의 1", "사분의 일", "quarter"), 1.5: ("한 개 반", "한공기 반", "공기 반")}


def _today(ctx: ToolContext) -> date:
    return ctx.now.date()


def _meal_grounded(ctx: ToolContext, meal_type: str) -> bool:
    text = ctx.utterance.lower()
    draft = ctx.session.state.get("meal_draft") or {}
    return any(w in text for w in _MEAL_WORDS.get(meal_type, ())) or draft.get("meal_type") == meal_type


def _food_grounded(ctx: ToolContext, name: str) -> bool:
    n = compact(name)
    if not n:
        return False
    st = ctx.session.state
    known = [compact(i.get("food_name", "")) for i in (st.get("meal_draft") or {}).get("items", [])]
    known += [compact(x) for x in st.get("meal_recognized") or []]
    return n in compact(ctx.utterance) or n in known


def _qty_grounded(ctx: ToolContext, q: float) -> bool:
    text = ctx.utterance
    if q.is_integer() and int(q) in mentioned_quantities(text):
        return True
    if any(w in text for w in _FRACTIONS.get(q, ())):
        return True
    draft_q = [i.get("quantity") for i in (ctx.session.state.get("meal_draft") or {}).get("items", [])]
    return q in draft_q


def _fmt(v: float | None) -> str:
    return "" if v is None else (str(int(v)) if float(v).is_integer() else str(v))


def _spoken_grams(ctx: ToolContext) -> dict[str, float]:
    text = normalize_numerals(ctx.utterance)
    day = parse_date(text, _today(ctx))
    _, meal_words, _ = parse_meal(text)
    known = nutrition_lookup.known_names(ctx.conn)
    known_name = lambda value: "".join(value.lower().split()) in known
    values: dict[str, set[float]] = {}
    for food in parse_foods(text, day["matched"], meal_words, known_name):
        if food["grams"] is not None:
            values.setdefault(compact(food["name"]), set()).add(food["grams"])
    return {name: next(iter(amounts)) for name, amounts in values.items() if len(amounts) == 1}


def create_log_draft(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    if (ctx.session.state.get("meal_photo_needs_labels")
            and ctx.session.state.get("domain") == "meal"
            and not re.search(r"일지|기록|저장", ctx.utterance)):
        return set_photo_labels(ctx, {"labels": [item["food_name"] for item in a.get("items", [])]})
    today = _today(ctx)
    log_date = a.get("log_date") or today.isoformat()
    try:
        d = date.fromisoformat(log_date)
    except ValueError:
        return Outcome("clarify", message="어느 날짜의 식사인가요?", error_code="DATE_INVALID",
                       clarification={"question": "어느 날짜의 식사인가요?", "options": []})
    if d > today:
        return Outcome("error", error_code="FUTURE_DATE", message="미래 날짜에는 식사를 기록할 수 없습니다.")
    if (today - d).days > 365:
        return Outcome("error", error_code="DATE_OUT_OF_RANGE", message="1년보다 오래된 날짜는 기록할 수 없습니다.")
    if planned_meal(ctx.utterance):
        return Outcome("clarify", error_code="MEAL_NOT_EATEN_YET",
                       message="아직 드시지 않은 식사는 기록하지 않습니다. 드신 뒤에 말씀해 주세요.",
                       clarification={"question": "드신 뒤에 다시 말씀해 주세요.", "options": []})
    state = ctx.session.state
    previous = {compact(item["food_name"]): item for item in (state.get("meal_draft") or {}).get("items", [])}
    grams_by_name = _spoken_grams(ctx)
    items, dropped, warnings = [], [], []
    for it in a.get("items") or []:
        name = it["food_name"]
        if not _food_grounded(ctx, name):
            dropped.append(name)
            continue
        q = it.get("quantity")
        if q is not None and not _qty_grounded(ctx, float(q)):
            warnings.append(f"quantity_not_said:{name}")
            q = None
        old = previous.get(compact(name), {})
        items.append({"food_name": name, "quantity": q, "unit": it.get("unit"),
                      "grams": grams_by_name.get(compact(name), old.get("grams")),
                      "nutrition_ref_id": old.get("nutrition_ref_id")})
    meal_type = a.get("meal_type")
    if meal_type and not _meal_grounded(ctx, meal_type):
        meal_type = None  # the model guessed a meal the person did not say
    state["domain"] = "meal"
    state.pop("meal_reference_choice", None)
    state["meal_dropped"], state["meal_warnings"] = dropped, warnings
    if items:
        state["meal_draft"] = {"log_date": d.isoformat(), "meal_type": meal_type, "items": items}
    if not items:
        return Outcome("clarify", message="무엇을 드셨는지 말씀해 주세요. (예: 밥 반 공기, 김치찌개)",
                       error_code="FOOD_REQUIRED" if not dropped else "FOOD_NOT_GROUNDED",
                       clarification={"question": "무엇을 드셨나요?", "options": []}, data={"dropped": dropped})
    if not meal_type:
        return Outcome("clarify", message="아침, 점심, 저녁, 간식 중 어느 끼니인가요?", error_code="MEAL_TYPE_REQUIRED",
                       clarification={"question": "어느 끼니인가요?", "options": [
                           {"label": MEAL_KO[k], "value": k} for k in ("breakfast", "lunch", "dinner", "snack")]})
    return _prepare_diary_confirmation(ctx)


def _prepare_diary_confirmation(ctx: ToolContext) -> Outcome:
    state = ctx.session.state
    payload = state["meal_draft"]
    items = payload["items"]
    try:
        computed = [meal_diary.compute_item(ctx.conn, item) for item in items]
    except ApiError as exc:
        return Outcome("error", error_code=exc.code, message=exc.message)
    for index, item in enumerate(computed):
        if (not items[index].get("skip_reference_choice") and item["grams"] is not None
                and item["generic_match"] and item["candidates"]):
            choices = item["candidates"][:3]
            state["meal_reference_choice"] = {"index": index, "choices": choices}
            question = f"{item['food_name']} {_fmt(item['grams'])}g의 부위나 조리법을 선택해 주세요."
            return Outcome("clarify", message=question, clarification={"question": question, "options":
                [{"label": option["food_name"], "value": option["id"]} for option in choices] +
                [{"label": "영양 미정으로 기록", "value": "unknown"}]})
    lines = []
    for c in computed:
        amt = f"{_fmt(c['grams'])}g" if c["grams"] is not None else _fmt(c["quantity"]) + (c["unit"] or "")
        lines.append(f"{c['food_name']} {amt}".strip() + " · " + meal_diary.nutrition_line(c))
    summary = f"{payload['log_date']} {MEAL_KO[payload['meal_type']]}: " + ", ".join(lines)
    conf = confirmations.create(ctx.conn, ctx.session.session_id, "meal.create_log", payload, summary,
                                ctx.settings.agent_confirmation_ttl_seconds)
    msg = summary + ". 저장할까요?"
    dropped = state.get("meal_dropped") or []
    warnings = state.get("meal_warnings") or []
    if dropped:
        msg += f" (말씀에 없는 음식 {', '.join(dropped)}은(는) 제외)"
    return Outcome("confirm", message=msg, data={"items": computed, "warnings": warnings, "dropped": dropped},
                   confirmation={"id": conf["id"], "action": "meal_create_log", "summary": summary,
                                 "expires_at": conf["expires_at"]})


def select_nutrition_reference(ctx: ToolContext) -> Outcome | None:
    state = ctx.session.state
    choice = state.get("meal_reference_choice")
    draft = state.get("meal_draft")
    if state.get("domain") != "meal" or not choice or not draft:
        return None
    text = re.sub(r"(?:으로|로)(?:해줘|해주세요)?$", "", compact(ctx.utterance))
    item = draft["items"][choice["index"]]
    matches = [option for option in choice["choices"] if compact(option["food_name"]) == text]
    if not matches and len(text) >= 3 and text != compact(item["food_name"]):
        matches = [option for option in choice["choices"] if compact(option["food_name"]).startswith(text)]
    ref = matches[0] if len(matches) == 1 else None
    if ref is None and text != "영양미정으로기록":
        return None
    if ref is not None:
        item["nutrition_ref_id"] = ref["id"]
    else:
        item["skip_reference_choice"] = True
    state.pop("meal_reference_choice")
    return _prepare_diary_confirmation(ctx)


@confirmations.executor("meal.create_log")
def _exec_log(conn, settings, payload: dict[str, Any], key: str) -> dict[str, Any]:
    from ...services.diary_parser import get_tz
    from datetime import datetime

    today = datetime.now(get_tz(settings.app_timezone)).date()
    r = meal_diary.create_log(conn, log_date=payload["log_date"], meal_type=payload["meal_type"], items=payload["items"],
                              idempotency_key=key, confirmed=True, today=today, source="voice", utterance=None)
    log = r["log"]
    return {"kind": "meal_log", "log_id": log["id"], "log_date": log["log_date"], "meal_type": log["meal_type"],
            "items": len(log["items"]), "replayed": r["replayed"],
            "message": f"{log['log_date']} {log['meal_label']} 식사일지를 저장했습니다. " +
                       " / ".join(f"{item['food_name']} · {meal_diary.nutrition_line(item)}" for item in log["items"])}


def get_history(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    today = _today(ctx)
    log_date = a.get("log_date") or today.isoformat()
    try:
        date.fromisoformat(log_date)
    except ValueError:
        return Outcome("clarify", message="어느 날짜의 기록인가요?", clarification={"question": "어느 날짜?", "options": []})
    meal_type = a.get("meal_type")
    s = meal_diary.summary(ctx.conn, log_date, meal_type)
    logs = meal_diary.list_logs(ctx.conn, log_date, meal_type)
    ctx.session.state["domain"] = "meal"
    if not logs:
        return Outcome("data", message=f"{log_date} {MEAL_KO.get(meal_type, '') if meal_type else ''} 식사 기록이 없습니다."
                       .replace("  ", " "), data={"logs": []})
    return Outcome("data", message=s["speech_text"], data={
        "logs": [{"id": lg["id"], "meal_type": lg["meal_type"], "foods": [i["food_name"] for i in lg["items"]]} for lg in logs],
        "totals": s.get("totals"), "lines": s.get("display_lines"), "is_estimate": s.get("is_estimate")})


def analyze_photo(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    phase = a["phase"]
    st = ctx.session.state
    st["domain"] = "meal"
    if phase == "after" and not st.get("meal_session_id"):
        return Outcome("clarify", message="식전 사진이 없습니다. 식전 사진부터 촬영할까요?", error_code="BEFORE_PHOTO_REQUIRED",
                       clarification={"question": "식전 사진을 먼저 찍을까요?", "options": []})
    action = {"type": "capture_image", "purpose": f"meal_{phase}", "action_id": uuid.uuid4().hex[:16],
              "camera_mode": "default", "hint": "식판 전체가 보이게 촬영하세요." + (" (식전)" if phase == "before" else " (식후)")}
    st["pending_action"] = action
    return Outcome("action", message=action["hint"], action=action)


def finish_photo_analysis(conn, settings, state, sid: str) -> Outcome:
    res = meal_comparison.analyze(conn, settings.upload_dir, sid)
    state["meal_analyzed"] = True
    parts = []
    for food in res["foods"]:
        ratio = food.get("estimated_consumed_ratio")
        parts.append(f"{food['label']} " + (f"약 {round(ratio * 100)}% 섭취" if ratio is not None else "섭취량 계산 불가"))
    return Outcome("data", message="식후 비교(2D 사진 추정): " + ", ".join(parts)
                   + ". 식사일지에 저장하려면 끼니와 함께 말씀하세요.",
                   data={"meal_session_id": sid, "foods": [
                       {k: food.get(k) for k in ("label", "estimated_consumed_ratio", "estimated_consumed_grams", "kcal",
                                                "intake_status")} for food in res["foods"]], "is_estimate": True,
                         "is_demo": bool(res.get("is_demo"))})


def set_photo_labels(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    state = ctx.session.state
    sid = state.get("meal_session_id")
    labels = list(dict.fromkeys(label for label in a["labels"] if compact(label) and compact(label) in compact(ctx.utterance)))
    if not sid or not labels:
        question = "식전 사진부터 촬영할까요?" if not sid else "사진 속 음식 이름을 말씀해 주세요."
        return Outcome("clarify", message=question, clarification={"question": question, "options": []})
    session = meal_comparison.get_session(ctx.conn, sid)
    detected = session["photos"]["before"].get("detected_regions") or []
    candidates = {compact(item["label"]): item for item in state.get("meal_photo_candidates", [])}
    items = []
    for label in labels:
        known = candidates.get(compact(label), {})
        exact = nutrition_lookup.match(ctx.conn, label, limit=1)["exact"]
        region = known.get("before_region")
        if not region and len(labels) == len(detected) == 1:
            region = detected[0]["region"]
        items.append({"label": label, "nutrition_ref_id": exact["id"] if exact else None, "before_region": region})
    meal_comparison.set_items(ctx.conn, sid, items)
    state.update(domain="meal", meal_photo_needs_labels=False, meal_analyzed=False)
    if "after" in session["photos"]:
        return finish_photo_analysis(ctx.conn, ctx.settings, state, sid)
    return Outcome("data", message=f"사진에 음식 이름을 반영했습니다 ({', '.join(labels)}). 식후 사진을 촬영해 주세요.",
                   data={"meal_session_id": sid, "labels": labels})


def save_photo_analysis(ctx: ToolContext, a: dict[str, Any]) -> Outcome:
    st = ctx.session.state
    sid = st.get("meal_session_id")
    if not sid or not st.get("meal_analyzed"):
        return Outcome("clarify", message="저장할 사진 분석 결과가 없습니다. 식전·식후 사진을 먼저 촬영해 주세요.",
                       error_code="ANALYSIS_NOT_FOUND", clarification={"question": "사진을 촬영할까요?", "options": []})
    meal_type = a.get("meal_type")
    if not meal_type or not _meal_grounded(ctx, meal_type):
        return Outcome("clarify", message="아침, 점심, 저녁, 간식 중 어느 끼니인가요?", error_code="MEAL_TYPE_REQUIRED",
                       clarification={"question": "어느 끼니인가요?", "options": [
                           {"label": MEAL_KO[k], "value": k} for k in ("breakfast", "lunch", "dinner", "snack")]})
    log_date = a.get("log_date") or _today(ctx).isoformat()
    summary = f"{log_date} {MEAL_KO[meal_type]}: 사진 분석 결과 저장 (섭취 비율은 2D 사진 추정치)"
    conf = confirmations.create(ctx.conn, ctx.session.session_id, "meal.from_session",
                                {"session_id": sid, "meal_type": meal_type, "log_date": log_date}, summary,
                                ctx.settings.agent_confirmation_ttl_seconds)
    return Outcome("confirm", message=summary + ". 저장할까요?",
                   confirmation={"id": conf["id"], "action": "meal_from_session", "summary": summary,
                                 "expires_at": conf["expires_at"]})


@confirmations.executor("meal.from_session")
def _exec_from_session(conn, settings, payload: dict[str, Any], key: str) -> dict[str, Any]:
    from ...services.diary_parser import get_tz
    from datetime import datetime

    r = meal_diary.from_session(conn, payload["session_id"], meal_type=payload["meal_type"], log_date=payload["log_date"],
                                confirmed=True, today=datetime.now(get_tz(settings.app_timezone)).date())
    log = r["log"]
    return {"kind": "meal_log", "log_id": log["id"], "replayed": r["replayed"],
            "message": f"사진 분석 결과를 {log['log_date']} {log['meal_label']} 식사일지로 저장했습니다 (서버 DB 기록)."}


def register(reg: Registry) -> None:
    meal = {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"],
            "description": "only if the person said it (아침/점심/저녁/간식)"}
    day = {"type": "string", "maxLength": 10, "description": "YYYY-MM-DD resolved from the person's words; omit = today"}
    reg.add(Tool("meal.create_log_draft", "PREPARE a meal diary entry for the person to confirm (does not save). "
                 "Use food names exactly as the person said them; quantity/unit only if said (밥 반 공기 -> 0.5 공기). "
                 "Never invent calories. For a correction call again with the full corrected list.",
                 {"type": "object", "properties": {
                     "log_date": day, "meal_type": meal,
                     "items": {"type": "array", "minItems": 1, "maxItems": 15, "items": {
                         "type": "object", "properties": {
                             "food_name": {"type": "string", "minLength": 1, "maxLength": 40},
                             "quantity": {"type": "number", "minimum": 0.1, "maximum": 20},
                             "unit": {"type": "string", "maxLength": 10},
                             "grams": {"type": "number", "minimum": 1, "maximum": 5000}},
                         "required": ["food_name"]}}},
                  "required": ["items"]}, create_log_draft, "meal", mutates=True, needs_confirmation=True))
    reg.add(Tool("meal.get_history", "Read saved meal diary entries for a date (and meal). Read only.",
                 {"type": "object", "properties": {"log_date": day, "meal_type": {**meal, "description": "optional filter"}}},
                 get_history, "meal"))
    reg.add(Tool("meal.analyze_photo", "Ask the glasses to photograph the meal tray: phase=before (식전) or after (식후). "
                 "Food names from the photo are AI candidates; eaten share is a 2D estimate.",
                 {"type": "object", "properties": {"phase": {"type": "string", "enum": ["before", "after"]}},
                  "required": ["phase"]}, analyze_photo, "meal"))
    reg.add(Tool("meal.set_photo_labels", "Apply food names the person just said to the current photographed meal "
                 "('사진 속 음식은 밥이야'). Use this when CONTEXT meal_photo_needs_labels is true. Does not save a diary entry.",
                 {"type": "object", "properties": {"labels": {"type": "array", "minItems": 1, "maxItems": 15,
                     "items": {"type": "string", "minLength": 1, "maxLength": 40}}}, "required": ["labels"]},
                 set_photo_labels, "meal", mutates=True))
    reg.add(Tool("meal.save_photo_analysis", "PREPARE saving the analysed before/after photo meal into the diary "
                 "(person confirms).", {"type": "object", "properties": {"meal_type": meal, "log_date": day}},
                 save_photo_analysis, "meal", mutates=True, needs_confirmation=True))

