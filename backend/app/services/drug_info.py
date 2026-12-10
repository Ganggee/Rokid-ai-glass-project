"""Drug permit information (MFDS 의약품 허가정보) for registered products only.

Read-only lookup by product name. Rows come from sample-data/drug_permits.csv, each with its MFDS source URL,
item code (품목기준코드) and check date; nothing is written from memory. This is permit information, kept separate
from the meal nutrition data and the device manuals. Choosing a medicine or a dose from symptoms is out of scope:
those requests are refused, and 용법·용량 is not stored or answered.
"""
from __future__ import annotations

import csv
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..config import REPO_ROOT

CSV_PATH = REPO_ROOT / "sample-data" / "drug_permits.csv"
SOURCE_LABEL = "식약처 의약품통합정보시스템 허가정보"
OUT_OF_SCOPE = ("증상에 맞는 약이나 복용량을 정하는 안내는 이 PoC 범위가 아닙니다. 의사 또는 약사와 상담하세요. "
                "등록된 제품명을 말하면 허가정보(업체, 성분·함량, 효능·효과)만 보여 드립니다.")
NO_DOSING = "용법·용량과 복용 여부 판단은 안내하지 않습니다. 의사·약사 지시와 허가정보 원문을 확인하세요."

# symptom -> "which medicine / how much" requests (not a lookup of a named product)
_RECOMMEND = re.compile(r"(무슨|어떤|뭘|무엇을?)\s*약|약\s*(추천|골라|뭐)|먹어도\s*(돼|되나|될까)|몇\s*(알|정|번)|"
                        r"얼마나\s*먹|복용(량|법|해도)|용량|하루에\s*몇|아픈데|아파서|아플\s*때")
_DRUG_WORDS = re.compile(r"(성분|함량|효능|효과|허가|업체|제조사|회사|어디\s*약|무슨\s*약이|정보|알려)")


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or "")).lower()


@lru_cache(maxsize=4)
def _load(path: str) -> tuple[dict[str, Any], ...]:
    p = Path(path)
    if not p.is_file():
        return ()
    with p.open(encoding="utf-8-sig", newline="") as fh:
        rows = []
        for r in csv.DictReader(fh):
            r = {k: (v or "").strip() for k, v in r.items()}
            r["alias_list"] = [a for a in (_norm(x) for x in r["aliases"].split(";")) if a]
            rows.append(r)
    return tuple(rows)


def rows(path: Path | None = None) -> tuple[dict[str, Any], ...]:
    return _load(str(path or CSV_PATH))


def find(text: str, path: Path | None = None) -> dict[str, Any] | None:
    """The registered drug named in the text (longest alias wins), or None."""
    q = _norm(text)
    best, best_len = None, 0
    for r in rows(path):
        for a in r["alias_list"]:
            if a and a in q and len(a) > best_len:
                best, best_len = r, len(a)
    return best


def by_item_seq(item_seq: str, path: Path | None = None) -> dict[str, Any] | None:
    return next((r for r in rows(path) if r["item_seq"] == str(item_seq).strip()), None)


def is_recommendation_request(text: str) -> bool:
    return bool(_RECOMMEND.search(text or ""))


def public(r: dict[str, Any]) -> dict[str, Any]:
    return {"item_seq": r["item_seq"], "product_name": r["product_name"], "company": r["company"],
            "etc_otc": r["etc_otc"], "permit_date": r["permit_date"], "ingredient_name": r["ingredient_name"],
            "ingredient_amount": r["ingredient_amount"], "ingredient_note": r["ingredient_note"],
            "efficacy": [x.strip() for x in r["efficacy"].split("|") if x.strip()], "storage": r["storage"],
            "source": {"label": SOURCE_LABEL, "url": r["source_url"], "detail": r["source_detail"],
                       "item_seq": r["item_seq"], "checked_at": r["checked_at"]},
            "kind": "drug_permit"}


def answer(text: str, path: Path | None = None) -> dict[str, Any]:
    """-> {status: ok | out_of_scope | not_found, message, drug?}. Message always ends with the source."""
    r = find(text, path)
    if r is None:
        if is_recommendation_request(text):
            return {"status": "out_of_scope", "message": OUT_OF_SCOPE, "drug": None}
        names = ", ".join(x["product_name"].split("(")[0] for x in rows(path)) or "없음"
        return {"status": "not_found", "drug": None,
                "message": f"등록된 의약품 허가정보에서 찾지 못했습니다. 현재 등록 제품: {names}."}
    d = public(r)
    name = d["product_name"].split("(")[0]
    src = f"(출처: {SOURCE_LABEL}, 품목기준코드 {d['item_seq']}, {d['source']['checked_at']} 확인)"
    t = text or ""
    dosing = is_recommendation_request(t)
    if re.search(r"(효능|효과|어디에\s*쓰|무슨\s*약)", t):
        body = f"{name} 허가 효능·효과: " + " / ".join(d["efficacy"])
    elif re.search(r"(업체|제조사|회사|어디\s*약)", t):
        body = f"{name}: {d['company']}, {d['etc_otc']}, 허가일 {d['permit_date']}"
    else:  # 성분 / 함량 / 정보 / bare name
        body = (f"{name} ({d['company']}, {d['etc_otc']}) 주성분: {d['ingredient_name']} {d['ingredient_amount']}"
                f" ({d['ingredient_note']}).")
    msg = body + " " + src + (" " + NO_DOSING if dosing else "")
    return {"status": "ok", "message": msg, "drug": d, "dosing_refused": dosing}


def mentions_drug_question(text: str, path: Path | None = None) -> bool:
    """A registered drug name is in the text (used for the deterministic route before the model)."""
    return find(text, path) is not None
