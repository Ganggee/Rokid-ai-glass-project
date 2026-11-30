"""Rule-based work-log structuring (Task 4, stage 1 — runs without any AI).

Input: the (edited) transcript plus what the person typed (place, assignee, products). Output: a draft the person
checks on the HUD. Principles, enforced here and re-checked for any AI output (worklog_llm.ground):
* only what was SAID is recorded: no number, place, device state or completion that is not in the text;
* observations / actions completed / follow-up actions are kept apart. A clause with a future or need marker
  ("필요", "내일", "예정") is never a completed action; an action word without a completion marker
  ("패치 한 개 교체.") goes to ``actions_unclear`` so the person decides;
* missing place / assignee / product / type are listed in ``uncertain_fields`` and left empty.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from typing import Any

PARSER_VERSION = "rules-v1"

_NATIVE_ONES = {"한": 1, "하나": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "석": 3, "네": 4, "넷": 4, "넉": 4, "다섯": 5,
                "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9}
_NATIVE_TENS = {"열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40, "쉰": 50}
_COUNTERS = ("세트", "박스", "상자", "묶음", "켤레", "개", "대", "장", "명", "건", "팩", "병", "통", "매", "벌", "줄")
_ONES = "하나|한|둘|두|셋|세|석|넷|네|넉|다섯|여섯|일곱|여덟|아홉"
_NUM_RE = re.compile(r"(?<![가-힣0-9])(?:(열|스물|스무|서른|마흔|쉰)\s*(" + _ONES + r")?|(" + _ONES + r"))"
                     r"\s*(" + "|".join(_COUNTERS) + r")(?![가-힣])")

# pre-merge review WORKLOG-02: "교체 안 했음" / "미완료" / "필요 없음" were recorded as done / follow-up
NOT_DONE = re.compile(r"(안\s*(했|함|됨|됐|해|된)|못\s*(했|함|해|됨)|(하|되)지\s*(않|못)|않았|못했|미완료|미완|미실시|미조치|"
                      r"완료\s*(안|못|되지)|아직\s*안)")
# independent review round 2: failure / skipped / postponed / refused / told-not-to / "it was not" are not done either
# ('연기' alone is also smoke, '깜빡임' a blinking LED, '이상 없이' normal - so only the action senses are matched)
NOT_DONE_2 = re.compile(r"(실패|불가|생략|깜[빡박]\s*(했|함|잊)|빠뜨|(교체|보충|수리|세척|충전|설치|조치|교환|부착|연결)\s*없이|취소|"
                        r"연기\s*(했|함|됨|하기로)|미뤘|미룸|거부|거절|말라|말래|아님|아니었|않음|중단|포기|"
                        r"(?<![가-힣])못\s+[가-힣]|(?<![가-힣])안\s+(끝|마치|마쳤|했|함|됨|돼|되|해))")
# hearsay or unknown: '교체했다고 들었음', '완료 여부 모름' -> completion not confirmed by the writer
UNSURE = re.compile(r"(들었|들음|(했|됐|된|한)다고|(이|였|완료|교체)?라고\s*(함|했|하|들)|여부\s*(모름|모르|불명|미상|확인\s*(필요|안|못))|"
                    r"모름|모르겠|모르는|확실하지|불확실|것\s*같|듯함|듯\s*하)")
NO_NEED = re.compile(r"필요\s*(없|X|x\b|하지\s*않)")
# independent review round 3: a blacklist of "not done" words can never be complete. 'Completed' therefore needs a
# plain completion ENDING and no attempt / obligation / hearsay / maybe / pending / '(X)' word anywhere; any other
# clause with an action is 'completion unclear', which the person settles with one tap on the HUD (safe side).
_DONE_ENDINGS = (r"했음|했다|했습니다|했어요|했어|했고|했으며|했으나|했지만|했는데|하였음|하였다|하였습니다|함|해\s*둠|해\s*뒀음|"
                 r"해\s*놨음|해\s*놓았음|됐음|됐다|되었음|되었습니다|완료|완료함|완료했음|완료했다|완료했습니다|완료됨|완료되었음|"
                 r"완료되었습니다|끝|끝남|끝났음|마침|마쳤음|마쳤다")
HEDGE = re.compile(r"(시도|뻔|어야|라던|다던|다더|더라|라더|라고|다고|(ㄹ|을|할|될|됐을|했을)\s*수|여부|확인\s*전|\(\s*x\s*\)|"
                   r"\bx\s*\)|모름|모르|같음|같다|듯|보류|아마|추정|예상|\?|"
                   # round 4: partial / conditional / intention
                   r"부분|일부|절반|반만|거의|[가-힣]만\s|(으|하|되)면|려고|기로|자고)", re.I)
FUTURE = ("필요", "예정", "해야", "할 것", "할것", "하겠", "할게", "할께", "요청", "내일", "모레", "다음 주", "다음주",
          "다음에", "추후", "나중에", "준비할", "보충할", "주문할", "바람", "요망", "부탁", "해 주세요", "해주세요")
COMPLETED = re.compile(r"(했음|했다|했습니다|했어요|했고|했으며|했으나|했지만|했는데|했어|됐음|됐다|되었음|되었습니다|완료|마쳤|끝냈|끝났|"
                       r"(?:교체|보충|수리|세척|충전|설치|회수|전달|정리|반납|폐기|소독|조치|교환|부착|연결|업데이트|포장|발송|"
                       r"청소|준비|주문)함)")
ACTION_STEMS = ("교체", "보충", "수리", "세척", "충전", "설치", "회수", "전달", "정리", "반납", "폐기", "소독", "조치", "교환",
                "재부착", "부착", "연결", "업데이트", "포장", "발송", "청소", "준비", "주문")
# round 4: the completion ending must follow the ACTION itself ('교체함', '교체는 했으나', '세척 완료했습니다'), not another
# verb after it ('교체 안내함', '교체하려고 함', '교체를 시작함', '교체 검토함' are not a done replacement)
DONE_END = re.compile(r"(" + "|".join(ACTION_STEMS) + r")(을|를|은|는|도|이|가)?\s*(완료\s*)?(" + _DONE_ENDINGS + r")\s*[.!]?$")
_STEMS = "|".join(ACTION_STEMS)
# round 5 (independent review): a state or a partial / wrong result is not a completed action - '미연결됨', '미교체함',
# '잘못 연결됨', '거꾸로 부착됨', '덜 충전됨', '반쯤 교체함', '2개만교체함', '50%만 충전됨', '교체 안하고', '못하고'
NOT_RIGHT = re.compile(r"((?<![가-힣])미\s*(" + _STEMS + r")|잘못|거꾸로|반대로|느슨|헐겁|덜\s|반쯤|"
                       r"(\d+\s*(개|%|장|매|팩)?|일부|반|하나)만\s*(" + _STEMS + r")|"
                       r"(?<![가-힣])(안|못)\s*하(고|지|여|였))")
CONTEXT_STEMS = ("확인", "점검", "방문", "운영", "교육", "참석", "진행")
PROBLEM = ("부족", "누락", "파손", "고장", "불량", "오염", "손상", "분실", "만료", "미작동", "깨짐", "찢어", "결함", "오작동",
           "빠짐", "빠졌")  # round 4: '교체했지만 다시 빠짐' must not end as '조치 완료'
NORMAL_RE = re.compile(r"(정상|양호|이상\s*없|문제\s*없|이상\s*무)")
PROBLEM_RE = re.compile(r"(" + "|".join(PROBLEM) + r"|이상(?!\s*(없|무))|문제(?!\s*없))")
PREDICATE_HAGO = ("부족", "정상", "확인", "점검", "교체", "보충", "준비", "필요", "이상", "완료", "세척", "충전", "설치", "회수",
                  "전달", "수리", "파손", "누락", "오염", "양호", "방문", "정리")

WORK_TYPES = (
    (("데모 키트", "데모키트", "구성품", "키트"), "데모 키트 구성품 점검"),
    (("전시회", "전시", "부스"), "전시회 부스 운영"),
    (("교육", "트레이닝", "설명회"), "교육 이력"),
    (("방문",), "현장 방문"),
    (("외관", "체험 장비", "장비"), "장비 점검"),
    (("누락", "고장", "파손", "이상"), "장비 이상/누락 점검"),
)
DEFAULT_WORK_TYPE = "기타 현장 기록"
FAMILIES = (
    ("케어센스 에어", ("케어센스 에어", "케어센스", "caresens air", "caresens")),
    ("하이카디", ("하이카디", "hicardi")),
    ("닥터눈", ("닥터눈", "dr. noon", "dr noon")),
)
STATUSES = ("정상", "조치 완료", "확인 필요", "기록")


def normalize_numbers(text: str) -> str:
    """'센서 두 개' -> '센서 2개'. Only number words directly before a counter are converted."""
    def rep(m: re.Match) -> str:
        tens, ones, counter = m.group(1), m.group(2) or m.group(3), m.group(4)
        return str(_NATIVE_TENS.get(tens or "", 0) + _NATIVE_ONES.get(ones or "", 0)) + counter
    return _NUM_RE.sub(rep, text)


def _split(text: str) -> list[str]:
    t = re.sub(r"(\S+?(?:했고|됐고|되었고|있고|없고|했으며|하며|이며))\s+", r"\1\n", text)
    t = re.sub(r"(\S+?)하고\s+", lambda m: m.group(0).rstrip() + "\n" if m.group(1) in PREDICATE_HAGO else m.group(0), t)
    t = re.sub(r"(\S+?)이고\s+", lambda m: m.group(0).rstrip() + "\n" if m.group(1) in PREDICATE_HAGO else m.group(0), t)
    t = re.sub(r"\s*그리고\s+", "\n", t)
    t = re.sub(r"(\S+(?:했으나|했지만|했는데|으나|지만))\s+", r"\1\n", t)  # contrast: "교체는 했으나 / 센서 교체 필요"
    parts = re.split(r"(?<=\?)\s*|[.!;\n,、]+", t)  # round 4: a '?' stays on its clause ("교체했음?" is a question)
    return [p.strip() for p in parts if p and p.strip()]


_TRAIL = re.compile(r"(했습니다|했어요|했음|했다|했고|했으며|했어|됐음|됐다|되었음|되었습니다|입니다|이에요|예요|해요|합니다|"
                    r"하고|이고|하며|이며|있고|없고|임|함)$")


def _clean(clause: str) -> str:
    c = clause.strip()
    if (NOT_DONE.search(c) or NOT_DONE_2.search(c) or NO_NEED.search(c) or UNSURE.search(c) or HEDGE.search(c)
            or NOT_RIGHT.search(c)):  # keep the ending verbatim
        return re.sub(r"\s+", " ", c).strip()
    for _ in range(2):
        m = _TRAIL.search(c)
        if not m:
            break
        tail = m.group(1)
        base = c[: m.start()].rstrip()
        if tail in ("있고",):
            c = base + " 있음"
        elif tail in ("없고",):
            c = base + " 없음"
        elif base:
            c = base
        else:
            break
    return re.sub(r"\s+", " ", c).strip()


def classify(clause: str) -> str:
    """'follow_up' | 'completed' | 'unclear' | 'context' | 'observation'."""
    if NOT_DONE.search(clause) or NOT_DONE_2.search(clause) or NO_NEED.search(clause) or NOT_RIGHT.search(clause):
        return "observation"  # a stated fact ("not replaced", "failed", "not needed") - never done, never a to-do
    if UNSURE.search(clause):
        return "unclear"      # hearsay / unknown: the person must say whether it was done
    if any(k in clause for k in FUTURE):
        return "follow_up"
    has_action = any(a in clause for a in ACTION_STEMS)
    if has_action and HEDGE.search(clause):
        return "unclear"
    if has_action and DONE_END.search(clause.strip()):
        return "completed"
    if has_action and not PROBLEM_RE.search(clause) and not NORMAL_RE.search(clause):
        return "unclear"
    if not PROBLEM_RE.search(clause) and not NORMAL_RE.search(clause) and any(c in clause for c in CONTEXT_STEMS):
        return "context"
    return "observation"


def _date_from_text(text: str, today: date) -> date | None:
    m = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일", text)
    if m:
        try:
            return date(today.year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
    head = text.strip()[:6]
    if head.startswith("어제"):
        return today - timedelta(days=1)
    if head.startswith("그제") or head.startswith("그저께"):
        return today - timedelta(days=2)
    return None


def _products(conn: sqlite3.Connection | None, text: str, typed: str | None) -> tuple[list[str], list[str]]:
    low = text.lower()
    names: list[str] = []
    for name, keys in FAMILIES:
        if any(k in low for k in keys):
            names.append(name)
    ids: list[str] = []
    if conn is not None:
        for r in conn.execute("SELECT product_id, aliases FROM products").fetchall():
            for a in (r["aliases"] or "").split(";"):
                a = a.strip().lower()
                if " " in a and a in low and r["product_id"] not in ids:  # multi-word aliases only (no bare '센서')
                    ids.append(r["product_id"])
    for t in re.split(r"[,;/]", typed or ""):
        t = t.strip()
        if t and t not in names:
            names.append(t)
    return names, ids


def _work_type(text: str) -> tuple[str, str | None]:
    for keys, label in WORK_TYPES:
        for k in keys:
            if k in text:
                return label, k
    return DEFAULT_WORK_TYPE, None


def derive(s: dict[str, Any]) -> dict[str, Any]:
    """Status, the '조치 완료 여부' flag and the summary recomputed from the lists (same rules as the HUD statusOf /
    summaryOf). Used at confirm and after the optional AI, so a saved record can never say 'done' or '확인 필요' in
    contradiction to its own lists (independent review round 6: admin confirm kept the preview status; the AI
    summary said '모두 완료함' for '센서 교체 안 했음')."""
    n = dict(s)
    obs, done = list(n.get("observations") or []), list(n.get("actions_completed") or [])
    todo, unclear = list(n.get("follow_up_actions") or []), list(n.get("actions_unclear") or [])
    problem = any(PROBLEM_RE.search(o) or NOT_DONE.search(o) or NOT_DONE_2.search(o) or NOT_RIGHT.search(o) for o in obs)
    if todo or unclear or problem:
        n["status"] = "확인 필요"
    elif done:
        n["status"] = "조치 완료"
    elif obs and all(NORMAL_RE.search(o) for o in obs):
        n["status"] = "정상"
    else:
        n["status"] = "기록"
    unc = [u for u in (n.get("uncertain_fields") or []) if u != "조치 완료 여부"]
    n["uncertain_fields"] = unc + (["조치 완료 여부"] if unclear else [])
    products = list(n.get("product_candidates") or [])
    parts = [(" ".join(products) + " " if products else "") + str(n.get("work_type") or DEFAULT_WORK_TYPE) + "."]
    for label, items in (("내용", n.get("context") or []), ("관찰", obs), ("완료", done), ("후속", todo),
                         ("완료 여부 확인 필요", unclear)):
        if items:
            parts.append(label + ": " + "; ".join(items) + ".")
    n["summary"] = " ".join(parts)[:1000]
    return n


def structure(transcript: str, *, today: date, conn: sqlite3.Connection | None = None, location: str | None = None,
              assignee: str | None = None, products_text: str | None = None, work_date: str | None = None,
              work_date_source: str = "server_default", photo_ids: list[str] | None = None,
              is_demo: bool = True, mark_done: bool = False) -> dict[str, Any]:
    """mark_done=False (default, WORKLOG_RULES_MARK_DONE=false): the rules never record an action as COMPLETED.
    Pre-merge review, five independent review rounds: every rule set still let some Korean wording of a not-done,
    partial or wrong result ('센서 안 연결했음', '오연결했음', '50% 충전했음') through as done. A clause the rules
    would call completed goes to 'completion unclear' word for word; only the person marks it done on the HUD or
    admin page. mark_done=True keeps the earlier automatic marking (known misclassification risk)."""
    text = normalize_numbers(re.sub(r"\s+", " ", transcript or "").strip())
    buckets: dict[str, list[str]] = {"observation": [], "completed": [], "follow_up": [], "unclear": [], "context": []}
    for clause in _split(text):
        kind = classify(clause)
        if kind == "completed" and not mark_done:
            kind, cleaned = "unclear", re.sub(r"\s+", " ", clause).strip()  # exactly as said
        else:
            cleaned = _clean(clause)
        if cleaned and cleaned not in buckets[kind]:
            buckets[kind].append(cleaned[:200])
    products, product_ids = _products(conn, text, products_text)
    wtype, wkey = _work_type(text)
    wd, wds = work_date, work_date_source
    if work_date_source == "server_default":
        d = _date_from_text(text, today)
        if d is not None:
            wd, wds = d.isoformat(), "transcript"
    obs, done, todo, unclear = buckets["observation"], buckets["completed"], buckets["follow_up"], buckets["unclear"]
    problem = any(PROBLEM_RE.search(o) or NOT_DONE.search(o) or NOT_DONE_2.search(o) or NOT_RIGHT.search(o) for o in obs)  # "not replaced" needs a check too
    if todo or unclear or problem:
        status = "확인 필요"
    elif done:
        status = "조치 완료"
    elif obs and all(NORMAL_RE.search(o) for o in obs):
        status = "정상"
    else:
        status = "기록"
    uncertain = []
    if not (location or "").strip():
        uncertain.append("장소")
    if not (assignee or "").strip():
        uncertain.append("담당자")
    if not products:
        uncertain.append("제품")
    if wkey is None:
        uncertain.append("작업 유형")
    if unclear:
        uncertain.append("조치 완료 여부")
    head = " ".join(products) + (" " if products else "") + wtype
    parts = [head + "."]
    if buckets["context"]:
        parts.append("내용: " + "; ".join(buckets["context"]) + ".")
    if obs:
        parts.append("관찰: " + "; ".join(obs) + ".")
    if done:
        parts.append("완료: " + "; ".join(done) + ".")
    if todo:
        parts.append("후속: " + "; ".join(todo) + ".")
    if unclear:
        parts.append("완료 여부 확인 필요: " + "; ".join(unclear) + ".")
    return {
        "work_date": wd, "work_date_source": wds, "work_type": wtype, "work_type_source": f"keyword:{wkey}" if wkey else "default",
        "product_candidates": products, "product_ids": product_ids,
        "location": (location or "").strip() or None, "assignee": (assignee or "").strip() or None,
        "context": buckets["context"], "observations": obs, "actions_completed": done, "follow_up_actions": todo,
        "actions_unclear": unclear, "status": status, "summary": " ".join(parts)[:1000],
        "uncertain_fields": uncertain, "photo_ids": list(photo_ids or []), "visual_observation_candidates": [],
        "is_demo": bool(is_demo), "structure_source": "rules", "parser_version": PARSER_VERSION, "warnings": [],
    }
