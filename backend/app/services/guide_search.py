"""Keyword / BM25 search over registered manual chunks (Task 3 P0-1).

Why not FTS5: Korean words carry particles ("연결이", "연결을"), so the index matches on (a) whole words,
(b) the word with common particles/endings removed and (c) Hangul character bigrams. The corpus is a few
manuals (hundreds of chunks), so scoring in Python per query is fast and needs no extension or model.
Embedding re-ranking is an optional later step (P1-2); nothing here depends on a model or a key.

Filters come FIRST: one product, one model, active + searchable documents only. Results always carry the
document title, version, page and an excerpt.
"""
from __future__ import annotations

import math
import re
import sqlite3
import unicodedata
from typing import Any

# Known products. Names only — no claim about their functions; answers exist only if an approved manual is registered.
CATALOG = (
    {"product_id": "HICARDI-M350", "name": "하이카디 M350", "family": "하이카디", "model": "M350",
     "aliases": ("하이카디 m350", "hicardi m350", "m350"), "family_aliases": ("하이카디", "hicardi")},
    {"product_id": "CARESENS-AIR", "name": "케어센스 에어", "family": "케어센스", "model": "CareSens Air",
     "aliases": ("케어센스 에어", "caresens air", "케어센스에어"), "family_aliases": ("케어센스", "caresens")},
    {"product_id": "DR-NOON", "name": "닥터눈", "family": "닥터눈", "model": "Dr.Noon",
     "aliases": ("닥터눈", "dr.noon", "dr noon", "drnoon"), "family_aliases": ()},
    {"product_id": "TOPCON-NW400", "name": "Topcon TRC-NW400", "family": "Topcon", "model": "NW400",
     "aliases": ("trc-nw400", "nw400", "nw 400", "엔더블유 사백"), "family_aliases": ()},
    {"product_id": "GLIA-STETHOSCOPE", "name": "글리아 청진기", "family": "Glia", "model": "Glia Stethoscope",
     "aliases": ("글리아 청진기", "글리아청진기", "glia stethoscope"), "family_aliases": ("글리아", "glia")},
    {"product_id": "DEMO-X100", "name": "DEMO 가상 장치 X100", "family": "DEMO", "model": "X100",
     "aliases": ("x100", "가상 장치 x100", "demo x100"), "family_aliases": ()},
    {"product_id": "DEMO-Y200", "name": "DEMO 가상 장치 Y200", "family": "DEMO", "model": "Y200",
     "aliases": ("y200", "가상 장치 y200", "demo y200"), "family_aliases": ()},
)
_STEPS = re.compile(r"^\s*(?:\d{1,2}[.)]|[①-⑳])\s+\S", re.M)
_PROCEDURAL = re.compile(r"(방법|어떻게|순서|절차|설치|연결|점검|하려면|how)", re.I)
SEARCHABLE = "d.active = 1 AND d.status = 'indexed' AND d.approval_status IN ('approved', 'demo')"

_PARTICLES = ("에서는", "으로는", "에서", "으로", "에게", "까지", "부터", "처럼", "하고", "이랑", "이나", "이면", "하면", "되면",
              "합니다", "니다", "해요", "하는", "하기", "했을", "할때", "할", "한", "해", "은", "는", "이", "가", "을", "를",
              "에", "의", "와", "과", "도", "만", "로", "요")
STOP = {"알려줘", "알려", "주세요", "방법", "어떻게", "뭐", "무엇", "뭐가", "어디", "어디부터", "해야", "하나요", "있나요", "좀", "줘",
        "어떤", "필요", "필요한가", "필요해", "되나요", "돼", "때", "경우", "가요", "인가요", "나요", "까요", "the", "how", "what",
        "do", "i", "to", "a", "is", "it", "제품", "기기", "장치", "사용법"}
SYNONYMS = {"연결": ("페어링", "연동", "블루투스"), "페어링": ("연결",), "설치": ("장착", "부착", "거치"), "점검": ("확인", "체크"),
            "부속품": ("구성품", "액세서리"), "구성품": ("부속품",), "충전": ("배터리",), "안됨": ("문제", "해결"),
            "세척": ("청소", "닦"), "씻": ("세척", "청소", "닦", "담그"),
            "물로": ("물에", "담그"), "보관": ("저장",), "경고": ("주의",), "오류": ("문제", "해결", "표시등")}


def _strip(word: str) -> str:
    for p in sorted(_PARTICLES, key=len, reverse=True):
        if word.endswith(p) and len(word) - len(p) >= 2:
            return word[: -len(p)]
    return word


def terms(text: str) -> list[str]:
    """Query/document terms: words, particle-stripped stems, Hangul bigrams of stems."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = t.replace("안 될", "안됨").replace("안될", "안됨").replace("안 돼", "안됨").replace("안돼", "안됨")
    out: list[str] = []
    for w in re.findall(r"[0-9a-z]+(?:\.[0-9a-z]+)?|[가-힣]+", t):
        out.append(w)
        stem = _strip(w)
        if stem != w:
            out.append(stem)
        if re.fullmatch(r"[가-힣]+", stem) and len(stem) >= 3:
            out.extend(stem[i:i + 2] for i in range(len(stem) - 1))
    return out


def query_terms(question: str, product: dict | None = None) -> list[str]:
    """Content terms of the question (stop words and product names removed)."""
    drop = set()
    if product:
        for a in product["aliases"] + product["family_aliases"] + (product["name"].lower(),):
            drop.update(terms(a))
    words = [w for w in re.findall(r"[0-9a-z]+|[가-힣]+", unicodedata.normalize("NFKC", question).lower())]
    content = []
    for w in words:
        stem = _strip(w)
        if w in STOP or stem in STOP or w in drop or stem in drop or len(stem) < 2:
            continue
        if stem.startswith("씻"):
            stem = "씻"
        content.append(stem)
    if "안됨" in "".join(terms(question)):
        content.append("안됨")
    return list(dict.fromkeys(content))


def _expand(stem: str) -> list[str]:
    return [stem] + list(SYNONYMS.get(stem, ()))


def norm_model(model: str | None) -> str:
    """'X-100', ' x100 ', 'Dr. Noon' -> 'x100', 'drnoon' (case, spaces, - _ . ignored)."""
    return re.sub(r"[\s\-_.]", "", unicodedata.normalize("NFKC", model or "")).lower()


def model_conflict(product: dict, model: str | None) -> bool:
    return bool(model) and norm_model(model) != norm_model(product["model"])


_MODEL_TOKEN = re.compile(r"(?<![a-z0-9])([a-z]{1,3})[\s\-]?(\d{2,4})([a-z]?)(?![a-z0-9])")


def named(alias: str, q: str) -> bool:
    """Alias appears as its own word: 'x100' is not named in 'x1000', '50x100mm' or 'sn x100123' (round 4)."""
    return re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", q) is not None


def _model_shape(m: str) -> tuple[str, int] | None:
    x = re.fullmatch(r"([a-z]{1,3})(\d{2,4})[a-z]?", norm_model(m))
    return (x.group(1), len(x.group(2))) if x else None


def other_model_in_question(question: str, product: dict) -> str | None:
    """A model code in the question that is not the selected product's model.

    Counted only when the code has the SHAPE of a catalog model (same letters + same number of digits as X100,
    Y200 or M350 - so X200 counts while Y200 is selected) or is another catalog product's name. Error codes
    (E101), batteries (CR2032, LR44), ratings (IP67) and screws (M3) are not models and never trigger it
    (independent review round 3: the 'family named -> any code' and 'one letter + 3 digits' rules refused them)."""
    q = unicodedata.normalize("NFKC", question or "").lower()
    own = norm_model(product["model"])
    shapes = {sh for p in CATALOG if (sh := _model_shape(p["model"]))}
    others = {norm_model(p["model"]) for p in CATALOG if p["product_id"] != product["product_id"]}
    for m in _MODEL_TOKEN.finditer(q):
        tok = m.group(1) + m.group(2) + m.group(3)
        if tok == own:
            continue
        own_shape = _model_shape(product["model"])
        same_line_longer = own_shape and m.group(1) == own_shape[0] and len(m.group(2)) >= own_shape[1]  # Y2000 vs Y200
        if tok in others or (m.group(1), len(m.group(2))) in shapes or same_line_longer:
            return tok.upper()
    own_names = set(product["aliases"]) | {product["name"].lower()}
    for p in CATALOG:  # another catalog product named by name (not by a shared family word)
        if p["product_id"] != product["product_id"] and any(named(a, q) and not any(a in o for o in own_names)
                                                            for a in p["aliases"]):
            return p["model"]
    return None


def candidates(conn: sqlite3.Connection, product_id: str, model: str | None = None,
               version: str | None = None) -> list[sqlite3.Row]:
    """Chunks of ONE product AND its catalog model only (pre-merge review RAG-02): a document stored under the same
    product_id with another model is never searched, even when the caller passes no model."""
    prod = by_id(product_id)
    if prod is None:
        return []
    if model_conflict(prod, model):
        return []
    sql = (f"SELECT c.*, d.manual_title, d.manual_version, d.revision_date, d.product_id, d.model, d.approval_status, "
           f"d.is_demo, d.source_filename FROM manual_chunks c JOIN manual_documents d ON d.id = c.document_id "
           f"WHERE {SEARCHABLE} AND d.product_id = ? AND c.quarantined = 0")
    args: list[Any] = [prod["product_id"]]
    rows_model = norm_model(prod["model"])
    if version:
        sql += " AND d.manual_version = ?"
        args.append(version)
    rows = conn.execute(sql + " ORDER BY d.revision_date DESC, c.chunk_index", args).fetchall()
    return [r for r in rows if norm_model(r["model"]) == rows_model]


def search(conn: sqlite3.Connection, question: str, product: dict, *, model: str | None = None,
           version: str | None = None, limit: int = 5) -> dict[str, Any]:
    rows = candidates(conn, product["product_id"], model, version)
    qt = query_terms(question, product)
    if not rows or not qt:
        return {"hits": [], "query_terms": qt, "searched_chunks": len(rows)}
    docs = [(r, terms((r["section"] or "") + "\n" + r["content"])) for r in rows]
    procedural = bool(_PROCEDURAL.search(question))
    n = len(docs)
    avgdl = sum(len(t) for _, t in docs) / n
    df: dict[str, int] = {}
    for _, toks in docs:
        for tok in set(toks):
            df[tok] = df.get(tok, 0) + 1
    hits = []
    for r, toks in docs:
        tf: dict[str, int] = {}
        for tok in toks:
            tf[tok] = tf.get(tok, 0) + 1
        score, matched = 0.0, 0
        for q in qt:
            best = 0.0
            for i, alt in enumerate(_expand(q)):
                f = tf.get(alt, 0) or sum(v for k, v in tf.items() if len(alt) >= 2 and k.startswith(alt))
                if not f:
                    continue
                idf = math.log(1 + (n - df.get(alt, 1) + 0.5) / (df.get(alt, 1) + 0.5))
                s = idf * f * 2.2 / (f + 1.2 * (0.5 + 0.5 * len(toks) / avgdl))  # b=0.5: short notes don't win
                best = max(best, s * (1.0 if i == 0 else 0.6))
            if best > 0:
                matched += 1
                score += best
        sec = terms(r["section"] or "")
        if score > 0 and any(any(t.startswith(alt) for t in sec) for q in qt for alt in _expand(q)):
            score *= 1.5  # the question names this section ("연결", "설치")
        if score > 0 and procedural and len(_STEPS.findall(r["content"])) >= 2:
            score *= 1.3  # "how to" question: a numbered procedure beats a one-line note
        if score > 0:
            hits.append({"chunk_id": r["id"], "document_id": r["document_id"], "title": r["manual_title"],
                         "version": r["manual_version"], "revision_date": r["revision_date"], "page": r["page_start"],
                         "page_end": r["page_end"], "section": r["section"], "content": r["content"],
                         "excerpt": r["content"][:240], "score": round(score, 4), "coverage": round(matched / len(qt), 3),
                         "is_demo": bool(r["is_demo"]), "approval_status": r["approval_status"],
                         "model": r["model"]})
    hits.sort(key=lambda h: (-h["coverage"], -h["score"]))
    return {"hits": hits[:limit], "query_terms": qt, "searched_chunks": n}


# ------------------------------------------------------------------ product resolution
def mentioned_products(question: str) -> tuple[list[dict], list[dict]]:
    """(exact product mentions, family-only mentions without a model)."""
    q = unicodedata.normalize("NFKC", question).lower()
    exact = [p for p in CATALOG if any(named(a, q) for a in p["aliases"])]
    family = [p for p in CATALOG if p not in exact and any(a in q for a in p["family_aliases"])
              and not any(e["family"] == p["family"] for e in exact)]
    return exact, family


def by_id(product_id: str | None) -> dict | None:
    if not product_id:
        return None
    pid = product_id.strip().upper()
    return next((p for p in CATALOG if p["product_id"] == pid), None)


def products(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    for p in CATALOG:
        docs = conn.execute(f"SELECT d.manual_title, d.manual_version, d.approval_status, d.is_demo FROM manual_documents d "
                            f"WHERE {SEARCHABLE} AND d.product_id = ?", (p["product_id"],)).fetchall()
        out.append({"product_id": p["product_id"], "name": p["name"], "model": p["model"], "family": p["family"],
                    "has_approved_manual": bool(docs), "is_demo": p["product_id"].startswith("DEMO-"),
                    "manuals": [{"title": d["manual_title"], "version": d["manual_version"],
                                 "approval_status": d["approval_status"]} for d in docs],
                    "note": None if docs else "승인된 문서 없음"})
    return out
