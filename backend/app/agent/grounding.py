"""Deterministic checks of model output against the person's own words (no model involved).

Why: a model can fill a missing quantity with 1, read "NW400" as 400, or turn "안 썼어" into a use request. These
checks run on the SERVER after the model chose a tool, so a wrong tool call is turned into a question instead of
a confirmation screen. They are intentionally narrow (a guard, not a parser): understanding stays with the model.
"""
from __future__ import annotations

import re

# native and Sino-Korean counting words that can carry a quantity
_NATIVE = {"한": 1, "하나": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "석": 3, "네": 4, "넷": 4, "넉": 4, "다섯": 5,
           "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10, "열한": 11, "열두": 12, "스무": 20, "스물": 20}
_SINO = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9, "십": 10}
_COUNTERS = r"(개|박스|상자|팩|매|장|ea|pcs?|box(es)?|통|세트|병|봉|봉지|묶음)"
# a number glued to latin letters or a hyphen is part of a model/code (NW400, X-100, M350), never a quantity
_ARABIC = re.compile(r"(?<![A-Za-z0-9\-_.])(\d{1,4})(?![A-Za-z0-9\-_])")
_NATIVE_RE = re.compile(r"(?<![가-힣])(" + "|".join(sorted(_NATIVE, key=len, reverse=True)) + r")\s*" + _COUNTERS + r"?")
_SINO_RE = re.compile(r"(?<![가-힣])(" + "|".join(_SINO) + r")\s*" + _COUNTERS)
_QUANTITY_REPLY = re.compile(
    r"(?:[0-9]{1,4}|" + "|".join((*_NATIVE, *_SINO)) + r")\s*(?:개|ea|pcs?)?"
    r"\s*(?:요|예요|이에요|입니다)?[.!~]*",
    re.I,
)
_ALL_FORMS = re.compile(r"(?<![가-힣])(하나|한|두|둘|세|셋)\s*(개|박스)?\s*(다|전부|모두)?")

# negated use: "안 썼어", "사용하지 않았어", "하나도 사용 안 했어", "쓴 적 없어"
_NEG_USE = re.compile(r"(안\s*(썼|씀|쓴|쓰|사용|했)|사용\s*(안|하지\s*않|하지\s*마|못)|쓰지\s*않|쓰지\s*마|"
                      r"하나도\s*(안|사용|쓰|못)|않았|안\s*했|(쓴|사용한)\s*(적|거)\s*(없|아니)|사용\s*전|\bdid\s*n[o']t\b|"
                      r"\bnot\s+used?\b|\bhaven'?t\s+used\b)")
_QUESTION_ONLY = re.compile(r"(인지\s*확인|인지\s*봐|몇\s*개|얼마나\s*남|남았(어|나|니|는지)|있(어|나|니|는지)\s*\??$|재고\s*(알려|확인|조회))")


def mentioned_quantities(text: str) -> set[int]:
    """Quantities the person actually said. Model-number digits (NW400) are excluded."""
    t = text or ""
    out: set[int] = set()
    for m in _ARABIC.finditer(t):
        out.add(int(m.group(1)))
    for m in _NATIVE_RE.finditer(t):
        word = m.group(1)
        # a bare "한"/"세"/"네"/"이" without a counter is too ambiguous (네 = yes); require the counter for them
        if m.group(2) or word in ("하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉", "스물"):
            out.add(_NATIVE[word])
    for m in _SINO_RE.finditer(t):
        out.add(_SINO[m.group(1)])
    return out


def negated_use(text: str) -> bool:
    return bool(_NEG_USE.search(text or ""))


def quantity_reply(text: str) -> int | None:
    """A standalone count can answer a previously grounded stock-use question."""
    if not _QUANTITY_REPLY.fullmatch(text.strip()):
        return None
    quantities = mentioned_quantities(text)
    return next(iter(quantities)) if len(quantities) == 1 else None


_USE_VERB = re.compile(r"(사용(?!법|\s*방법|\s*설명)|썼|씀|쓴|쓸게|차감|소모|빼|\buse|\bconsum)", re.I)


def says_use(text: str) -> bool:
    return bool(_USE_VERB.search(text or ""))


def looks_like_question(text: str) -> bool:
    return bool(_QUESTION_ONLY.search(text or ""))


def compact(s: str) -> str:
    return re.sub(r"[\s\-_.·]+", "", (s or "").lower())


_AFFIRM_WORDS = {"응", "어", "네", "넵", "예", "그래", "그래요", "좋아", "좋아요", "맞아", "맞아요", "확인", "확인해", "확인해줘",
                 "확인할게", "저장", "저장해", "저장해줘", "저장해주세요", "진행", "진행해", "진행해줘", "처리해", "처리해줘",
                 "사용해", "사용처리해", "그렇게", "해", "해줘", "해주세요", "줘", "부탁해", "그걸로", "ok", "okay", "yes", "confirm"}
_CANCEL = re.compile(r"^\s*(취소|취소해|취소해\s*줘|취소할게|취소할래|그만|그만해|안\s*할래|하지\s*마|됐어|아니야?\s*취소|"
                     r"cancel|stop|no)\s*[.!요]*\s*$", re.I)


def plain_affirmation(text: str) -> bool:
    """Every word of the utterance is a yes-word ('응', '네 저장해', '확인'): no product, number or correction.
    Only used when a confirmation is pending in THIS session; anything else goes to the model."""
    words = re.sub(r"[.!?,~요]+$", "", (text or "").strip().lower()).replace("사용 처리", "사용처리")
    words = [w.rstrip(".!?,~") for w in words.split()]
    return bool(words) and len(words) <= 4 and all(w in _AFFIRM_WORDS for w in words)


def plain_cancel(text: str) -> bool:
    return bool(_CANCEL.match(text or ""))


_PII = (
    (re.compile(r"\b\d{6}\s*-\s*[1-4]\d{6}\b"), "[주민번호]"),
    (re.compile(r"\b01[016789][\s-]?\d{3,4}[\s-]?\d{4}\b"), "[전화번호]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[이메일]"),
)


def redact(text: str) -> tuple[str, int]:
    """Mask obvious identifiers before text leaves the server. Names are NOT detected (documented limit)."""
    n = 0
    for rx, repl in _PII:
        text, k = rx.subn(repl, text)
        n += k
    return text, n


_PLANNED = re.compile(r"(먹을|마실|드실)\s*(거|게|께|래|예정|건데|꺼|까)|(먹으|마시|드시)려고")


def planned_meal(text: str) -> bool:
    """'점심에 밥 먹을 거야' / '내일 계란 먹을게' talk about a meal not eaten yet: never logged as eaten."""
    return bool(_PLANNED.search(text or ""))



_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_HANGUL = re.compile(r"[가-힣ᄀ-ᇿ㄰-㆏]")


def non_korean_transcript(text: str) -> bool:
    """Speech text that has Chinese characters and no Hangul at all: the recogniser chose the wrong language
    (Korean PoC). English-only text ("open AI agent") is not rejected."""
    t = text or ""
    return bool(_HAN.search(t)) and not _HANGUL.search(t)
