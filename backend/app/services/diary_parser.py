"""Rule-based Korean parser for voice meal-diary commands (no LLM, never writes).

Examples
  "2026년 11월 6일 아침 기록, 밥 한 공기랑 김치찌개 먹었어"  -> record, 2026-11-06, breakfast, foods
  "이천이십육년 십일월 육일 점심 기록 보여줘"                  -> view
  "어제 저녁 기록 읽어줘"                                     -> read
Date rules (advisor decisions 4-6), relative to `now` in APP_TIMEZONE:
  * year omitted  -> the most recent such date that is not in the future
  * day only ("6일") -> this month if not after today, else previous month; nonexistent day -> ask
  * "11/6" = month/day; 오늘/어제/그제/그저께; 엊그제 and weekdays -> ask; 내일/모레 -> future
  * the resolved date is fixed in the parse result (the client sends it back; never recomputed)
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

SINO = {"영": 0, "공": 0, "일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
SINO_UNITS = {"십": 10, "백": 100, "천": 1000}
NATIVE = {"한": 1, "하나": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "네": 4, "넷": 4, "다섯": 5, "여섯": 6,
          "일곱": 7, "여덟": 8, "아홉": 9, "열": 10, "반": 0.5}
MEALS = [
    ("breakfast", r"아침\s*식사|아침밥|아침|조식|breakfast"),
    ("lunch", r"점심\s*식사|점심밥|점심|중식|lunch"),
    ("dinner", r"저녁\s*식사|저녁밥|저녁|석식|dinner"),
    ("snack", r"간식|야식|snack"),
]
MEAL_KO = {"breakfast": "아침", "lunch": "점심", "dinner": "저녁", "snack": "간식"}
UNITS = "공기|그릇|인분|개|접시|조각|컵|잔|봉지|봉|줄|마리|장|스푼|숟가락|병|캔|팩|알|숟갈|쪽"
WEEKDAY = re.compile(r"[월화수목금토일]요일|주말|지난주|이번주")


def get_tz(name: str) -> tzinfo:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # Windows without tzdata: Asia/Seoul has no DST
        return timezone(timedelta(hours=9)) if name == "Asia/Seoul" else timezone.utc


def sino_to_int(s: str) -> int | None:
    total, cur = 0, 0
    if not s:
        return None
    for ch in s:
        if ch in SINO:
            cur = SINO[ch]
        elif ch in SINO_UNITS:
            total += (cur or 1) * SINO_UNITS[ch]
            cur = 0
        else:
            return None
    return total + cur


_SINO_CH = "영공일이삼사오육칠팔구십백천"


def normalize_numerals(text: str) -> str:
    """'이천이십육년 십일월 육일' -> '2026년 11월 6일' (only before 년/월/일 units)."""
    def rep(unit):
        def _r(m):
            n = sino_to_int(m.group(2))
            return m.group(1) + (str(n) if n is not None else m.group(2)) + unit
        return _r
    t = re.sub(rf"(^|[\s,]|\d)([{_SINO_CH}]+)년", rep("년"), text)
    t = re.sub(r"(^|[\s,년])([영일이삼사오육칠팔구십]+)월(?!요일)", rep("월"), t)
    t = re.sub(r"(^|[\s,월])([일이삼사오육칠팔구십]+)일(?!요일)", rep("일"), t)
    return t


def _safe_date(y, m, d) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


# Temporal words the parser does not resolve. If any remains after the date was parsed, the
# parser ASKS instead of falling back to today (review P-2).
UNRESOLVED_TEMPORAL = re.compile(
    r"(지난|저번|이번|다음)\s*(주|달|해)?|재작년|작년|올해|금년|내년|며칠\s*(전|후)?|주말|[월화수목금토일]?요일|"
    r"\d+\s*(주|달|개월|년)\s*(전|후|뒤)|last|next|week|month|ago")
TEMPORAL_FRAGMENT = re.compile(r"^(엊|그끄|그저께|그제|어제|오늘|내일|모레)|\d+\s*(일|월|년)$")
MONTH_REL = {"지난": -1, "저번": -1, "이번": 0, "다음": 1}
YEAR_REL = {"재작년": -2, "작년": -1, "지난해": -1, "올해": 0, "금년": 0, "내년": 1}


def _add_months(d: date, n: int) -> tuple[int, int]:
    m = d.month - 1 + n
    return d.year + m // 12, m % 12 + 1


def parse_date(text: str, today: date) -> dict[str, Any]:
    """{'date': iso|None, 'status': ok|missing|ask|future|out_of_range, 'matched': str, 'relative': bool}"""
    t = text
    out = {"date": None, "status": "missing", "matched": "", "relative": False, "question": None}

    def done(d: date | None, matched: str, relative=False, question=None):
        rest = t.replace(matched, " ", 1) if matched else t
        if d is not None and UNRESOLVED_TEMPORAL.search(rest):
            d, question = None, f"'{UNRESOLVED_TEMPORAL.search(rest).group(0)}' 날짜 표현을 이해하지 못했습니다. 날짜로 말씀해 주세요 (예: 11월 6일)"
        if d is None:
            out.update(status="ask", matched=matched, question=question or "날짜를 다시 말씀해 주세요 (예: 11월 6일)")
            return out
        out.update(date=d.isoformat(), matched=matched, relative=relative)
        if d > today:
            out["status"] = "future"
        elif (today - d).days > 365:
            out["status"] = "out_of_range"
        else:
            out["status"] = "ok"
        return out

    m = re.search(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일", t) or re.search(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", t)
    if m:
        return done(_safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3))), m.group(0))
    m = re.search(r"(재작년|작년|지난해|올해|금년|내년)\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일", t)
    if m:
        return done(_safe_date(today.year + YEAR_REL[m.group(1)], int(m.group(2)), int(m.group(3))), m.group(0), True)
    m = re.search(r"(지난|저번|이번|다음)\s*달\s*(\d{1,2})\s*일", t)
    if m:
        y, mo = _add_months(today, MONTH_REL[m.group(1)])
        return done(_safe_date(y, mo, int(m.group(2))), m.group(0), True,
                    question=f"{mo}월에는 {m.group(2)}일이 없습니다. 날짜를 다시 말씀해 주세요")
    m = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일", t) or re.search(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])", t)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        cand = _safe_date(today.year, mo, d)
        if cand is None and not (mo == 2 and d == 29):
            return done(None, m.group(0))
        if cand is None or cand > today:
            cand = _safe_date(today.year - 1, mo, d)
        return done(cand, m.group(0))
    m = re.search(r"(\d{1,2})\s*일\s*(전|前)", t)
    if m:
        return done(today - timedelta(days=int(m.group(1))), m.group(0), True)
    m = re.search(r"엊그저께|엊그제|그끄저께|그끄제", t)
    if m:
        return done(None, m.group(0), question=f"'{m.group(0)}'가 며칠인지 날짜로 말씀해 주세요")
    if WEEKDAY.search(t):
        return done(None, WEEKDAY.search(t).group(0), question="요일 대신 날짜로 말씀해 주세요 (예: 11월 6일)")
    rel = [("그저께", -2), ("그제", -2), ("어젯밤", -1), ("어젯저녁", -1), ("엊저녁", -1), ("엊밤", -1), ("어제", -1),
           ("오늘", 0), ("모레", 2),
           ("내일", 1), ("yesterday", -1), ("today", 0), ("tomorrow", 1),
           # "just now" words mean today (review R-3); the confirmation screen still shows the full date
           (r"조금\s*전에?", 0), (r"좀\s*전에?", 0), ("아까", 0), ("방금", 0)]
    for word, delta in rel:
        if re.search(word, t, re.I):
            return done(today + timedelta(days=delta), re.search(word, t, re.I).group(0), relative=True)
    m = re.search(r"(?<![\d월])(\d{1,2})\s*일(?!요일)", t)
    if m:
        d = int(m.group(1))
        cand = _safe_date(today.year, today.month, d)
        if cand is None or cand > today:
            prev_month_last = today.replace(day=1) - timedelta(days=1)
            cand = _safe_date(prev_month_last.year, prev_month_last.month, d)
            if cand is None:
                return done(None, m.group(0), question=f"{prev_month_last.month}월에는 {d}일이 없습니다. 날짜를 다시 말씀해 주세요")
        return done(cand, m.group(0))
    if UNRESOLVED_TEMPORAL.search(t):
        return done(None, "", question=f"'{UNRESOLVED_TEMPORAL.search(t).group(0)}' 날짜 표현을 이해하지 못했습니다. "
                                       "날짜로 말씀해 주세요 (예: 11월 6일)")
    return out


def parse_meal(text: str) -> tuple[str | None, str, list[str]]:
    found = []
    for key, pat in MEALS:
        m = re.search(pat, text, re.I)
        if m:
            found.append((m.start(), key, m.group(0)))
    found.sort()
    if not found:
        return None, "", []
    return found[0][1], found[0][2], [k for _, k, _ in found]


def parse_intent(text: str) -> str:
    t = text.strip()
    if re.fullmatch(r"(취소|그만|아니(요|오)?|cancel|no)\s*[.!]?", t, re.I):
        return "cancel"
    if re.fullmatch(r"(확인|기록\s*확인|저장\s*확인|예|네|응|맞아|confirm|yes|ok(ay)?)\s*[.!]?", t, re.I):
        return "confirm"
    if re.search(r"읽어|들려|말해\s*줘|소리로|read", t, re.I):
        return "read"
    if re.search(r"보여|조회|로그|뭐\s*먹었|무엇을\s*먹었|show|view", t, re.I):
        return "view"
    if re.search(r"기록|저장|먹었|먹음|먹은|추가|\blog\b|record", t, re.I):
        return "record"
    return "unknown"


# whole tokens that carry no food name
FILLER_TOKENS = {"기록", "기록해", "기록해줘", "기록해주세요", "기록좀", "좀", "저장", "저장해", "저장해줘", "추가", "추가해",
                 "추가해줘", "먹었어", "먹었어요", "먹었다", "먹었음", "먹음", "먹은", "먹은거", "거", "것", "식사", "했어", "줘",
                 "밤", "밤에", "새벽", "새벽에", "낮", "낮에",
                 "으로", "로", "에", "에는", "은", "는", "을", "를", "도", "log", "record", "ate", "had", "i", "for"}
CONJ_SUFFIX = ("이랑", "랑", "하고")          # "A랑 B": item boundary
COPULA_SUFFIX = ("이었어요", "이었어", "이었음", "이었다", "였어요", "였어", "였음", "였다", "이에요", "예요")
DRINK_VERB = re.compile(r"(마셨|마심|마셔|마신|드셨|들었)\S*")
PLACE_SUFFIX = "에서"                            # "회사에서": a place, not a food (review R-6)
SOFT_SUFFIX = ("와", "과")                      # only when the stem is a known food (사과 stays 사과)
PARTICLES = ("에는", "으로", "에서", "에", "로", "을", "를", "은", "는", "이", "가", "도", "만")
CORRECTION = re.compile(r"(아\s*)?아니(다|야|고|라)|말고|정정|잘못\s*말")


def _strip_token(tok: str, known) -> tuple[str, bool]:
    """Returns (token, ends_item). Particles are removed only at the END of a word and, except for the
    unambiguous conjunctions 랑/이랑/하고, only when the remainder is a dictionary word (review P-1)."""
    if known is not None and known(tok):
        return tok, False
    for suf in COPULA_SUFFIX:  # "김밥이었어" -> 김밥 (review R-6)
        if tok.endswith(suf) and len(tok) > len(suf) and (known is None or known(tok[: -len(suf)])):
            return tok[: -len(suf)], True
    conj = [suf for suf in CONJ_SUFFIX if tok.endswith(suf) and len(tok) > len(suf)]
    if conj:
        # dictionary first: "떡볶이랑" -> 떡볶이 (랑), not 떡볶 (이랑)  (review R-2)
        if known is not None:
            for suf in sorted(conj, key=len):
                if known(tok[: -len(suf)]):
                    return tok[: -len(suf)], True
        suf = conj[0]
        if suf == "이랑" and len(tok) > 2:
            stem_i = tok[:-1]  # "...이" + "랑": keep 이 when the word looks like a food ending in 이 (구이/볶이/박이)
            if stem_i.endswith(("구이", "볶이", "박이", "튀김이")) and not stem_i.endswith("튀김이"):
                return stem_i, True
        return tok[: -len(suf)], True
    if known is None:
        return tok, False
    for suf in SOFT_SUFFIX:
        if tok.endswith(suf) and len(tok) > 1 and known(tok[:-1]):
            return tok[:-1], True
    for suf in PARTICLES:
        if tok.endswith(suf) and len(tok) > len(suf) and known(tok[: -len(suf)]):
            return tok[: -len(suf)], suf in ("에", "에는")
    return tok, False


def _quantity(c: str) -> tuple[str, dict]:
    item: dict[str, Any] = {"quantity": None, "unit": None, "grams": None}
    m = re.search(rf"(\d+(?:\.\d+)?|(?<![가-힣])[{_SINO_CH}]+)\s*(kg|킬로그램|g|그램)(?![a-z])", c, re.I)
    if m:
        number = float(m.group(1)) if m.group(1)[0].isdigit() else sino_to_int(m.group(1))
        if number is not None:
            item["grams"] = number * (1000 if m.group(2).lower() in ("kg", "킬로그램") else 1)
            c = (c[:m.start()] + c[m.end():]).strip()
    m = (re.search(rf"(\d+(?:\.\d+)?|한|하나|두|둘|세|셋|네|넷|다섯|여섯|일곱|여덟|아홉|열|반)\s*({UNITS})(\s*반)?", c)
         or re.search(r"(일|이|삼|사|오)\s*(인분)()", c))
    if m:
        q = m.group(1)
        num = float(q) if re.match(r"\d", q) else NATIVE.get(q, SINO.get(q))
        item["quantity"] = num + (0.5 if m.group(3) else 0)
        item["unit"] = m.group(2)
        c = (c[:m.start()] + c[m.end():]).strip()
    else:
        m = re.search(r"(\d+(?:\.\d+)?)\s*$", c)
        n = re.search(r"\s(하나|한|둘|두|셋|세|넷|네|다섯|여섯|일곱|여덟|아홉|열|반)\s*$", " " + c)
        if m and item["grams"] is None:
            item["quantity"] = float(m.group(1))
            c = c[:m.start()].strip()
        elif n:
            item["quantity"] = NATIVE[n.group(1)]
            c = (" " + c)[:n.start()].strip()
    return c, item


def parse_foods(text: str, date_matched: str, meal_matched: str, known=None) -> list[dict[str, Any]]:
    t = text
    for s in (date_matched, meal_matched):
        if s:
            t = t.replace(s, " ", 1)
    t = re.sub(r"\d{4}\s*년", " ", t)
    t = UNRESOLVED_TEMPORAL.sub(" ", t)  # never let a date fragment become part of a food name
    for _, pat in MEALS:  # other meal words (multiple meals are asked about separately)
        t = re.sub(pat, " ", t, flags=re.I)
    t = re.sub(r"(기록|저장|추가)\s*(해\s*(줘|주세요)?|좀)?", " ", t)
    t = re.sub(r"[,，+&]", " , ", t)
    chunks, cur = [], []
    for tok in t.split():
        low = tok.lower().strip(".!?~")
        if not low:
            continue
        if low in (",", "그리고", "및", "또", "하고", "랑", "이랑"):  # spaced "A 하고 B" (advisor M-3)
            chunks.append(cur)
            cur = []
            continue
        if low in FILLER_TOKENS or re.fullmatch(r"먹(었|은|음)\S*", low) or DRINK_VERB.fullmatch(low):
            continue
        if low.endswith(PLACE_SUFFIX) and len(low) > 2 and not (known is not None and known(low)):
            continue  # "회사에서", "집에서": place words
        word, ends = _strip_token(tok.strip(".!?~"), known)
        if word:
            cur.append(word)
        if ends:
            chunks.append(cur)
            cur = []
    chunks.append(cur)
    foods = []
    for ch in chunks:
        c = " ".join(ch).strip()
        if not c:
            continue
        rest, item = _quantity(c)
        name = rest.strip()
        if name:
            item.update(text=c, name=name)
            foods.append(item)
    return foods


def parse(text: str, now: datetime, known=None) -> dict[str, Any]:
    """`known(name) -> bool` is an optional dictionary (nutrition names/aliases) used for particle stripping."""
    raw = text.strip()
    norm = normalize_numerals(raw)
    today = now.date()
    intent = parse_intent(raw)
    d = parse_date(norm, today)
    meal, meal_matched, meals = parse_meal(norm)
    questions, warnings = [], []
    if intent == "unknown" and (meal or d["status"] != "missing"):
        probe = parse_foods(norm, d["matched"], meal_matched, known)
        if probe:
            intent = "record"  # date/meal + food without a verb (review P-3); still confirmed on the HUD
    if intent in ("record", "view", "read"):
        if d["status"] == "missing":
            if intent == "record" or meal:
                d.update(date=today.isoformat(), status="ok", relative=True, matched="")
                warnings.append("date_defaulted_to_today")
            else:
                questions.append("어느 날짜의 기록인가요?")
        if d["status"] == "ask":
            questions.append(d["question"])
        if d["relative"] and d["matched"] == "오늘" and now.hour < 4:
            warnings.append("late_night_today: 자정 이후입니다. 어제 기록이면 '어제'라고 말씀해 주세요")
        if len(set(meals)) > 1:
            questions.append("끼니를 하나만 말씀해 주세요 (아침, 점심, 저녁, 간식 중 하나)")
        if intent == "record":
            if d["status"] == "future":
                questions.append("미래 날짜에는 기록할 수 없습니다")
            if d["status"] == "out_of_range":
                questions.append("1년보다 오래된 날짜는 기록할 수 없습니다")
            if meal is None:
                if re.search(r"(^|\s)(밤|새벽)(에)?(\s|$)|어젯밤", norm):
                    questions.append("밤에 드신 건 저녁인가요, 간식(야식)인가요?")
                else:
                    questions.append("아침, 점심, 저녁, 간식 중 어느 끼니인가요?")
            if CORRECTION.search(norm):
                questions.append("정정하신 내용이 있습니다. 드신 음식을 처음부터 다시 말씀해 주세요")
    foods = parse_foods(norm, d["matched"], meal_matched, known) if intent == "record" else []
    frag = [f["name"] for f in foods if TEMPORAL_FRAGMENT.search(f["name"])]
    if frag and not any("날짜" in q for q in questions):  # a date word left inside a food name: never guess
        questions.append(f"'{frag[0]}'에 날짜 표현이 섞여 있습니다. 날짜와 음식을 다시 말씀해 주세요")
    if intent == "record" and not foods and not questions:
        questions.append("무엇을 드셨는지 말씀해 주세요 (예: 밥 한 공기, 김치찌개)")
    return {
        "text": raw, "normalized": norm, "intent": intent,
        "date": d["date"], "date_status": d["status"], "date_text": d["matched"],
        "meal_type": meal, "meal_label": MEAL_KO.get(meal) if meal else None,
        "foods": foods, "questions": questions, "warnings": warnings,
        "requires_confirmation": intent == "record" and not questions,
        "today": today.isoformat(), "resolved_at": now.isoformat(),
    }
