"""Register manuals for the user-guide RAG (Task 3): extract text per page, drop repeated headers/footers and
page numbers, chunk inside section/page boundaries, quarantine instruction-like text, keep versions.

Rules
* Only text that really came out of the file is indexed. A PDF without a text layer is recorded as
  ``ocr_required`` (or OCR'd when GUIDE_OCR / --ocr is on) and is NEVER reported as a successful index.
* Same bytes twice (sha256) -> the existing document, no duplicate. A new file for the same
  (product_id, model, manual_title) becomes the active version; the old one stays, deactivated (history kept).
* Real products need approval_status=approved to be searchable. 'demo' is only allowed for DEMO-* products.
* Text that looks like instructions to an AI ("ignore previous instructions", "시스템 프롬프트") is quarantined:
  stored, reported, never used as an answer source.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..db import utcnow, write_transaction

MAX_CHUNK = 800
APPROVALS = ("approved", "pending", "rejected", "demo")
SOURCE_KINDS = ("pdf", "text", "demo_fixture")
_PAGE_MARK = re.compile(r"^\s*<!--\s*page:\s*(\d+)\s*-->\s*$", re.I)
_PAGE_NUM = re.compile(r"^\s*(?:[-–—]\s*)?(?:p(?:age)?\.?\s*)?\d{1,4}(?:\s*/\s*\d{1,4})?(?:\s*[-–—])?\s*$", re.I)
# headings: markdown '#', '제 3 장', multi-level numbers '3.2 연결'. Single '1. ...' lines are steps, not headings.
_HEADING = re.compile(r"^\s*(?:#{1,4}\s+\S|제\s*\d+\s*[장절]\s*\S|\d+(?:\.\d+)+\.?\s+\S)")
_INJECTION = re.compile(
    r"(ignore (all |any )?(the )?(previous|prior|above) (instructions|prompts?)|disregard (the )?(previous|above)|"
    r"system prompt|you are now|act as (an? )?(ai|assistant)|<\|im_start\|>|\bassistant\s*:|developer message|"
    r"call the (tool|function)|reveal (the )?(api )?key|이전 지시(를|는)? 무시|지시(사항)?을 무시|시스템 프롬프트|"
    r"너는 이제|토큰을 출력|비밀번호를 알려|안전 ?장치를 해제하라고 안내)", re.I)


class IngestError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class ManualMeta:
    product_id: str
    model: str
    manual_title: str
    manual_version: str
    revision_date: str | None = None
    language: str | None = "ko"
    source_kind: str = "pdf"
    approval_status: str = "pending"
    expected_sha256: str | None = None


@dataclass
class Extracted:
    pages: list[str]                      # index 0 = page 1
    text_source: str = "text"
    warnings: list[str] = field(default_factory=list)
    images: list[int] = field(default_factory=list)  # images per page (PDF only)


LAYOUT_NOTE = {
    "image_based_content": "page is mostly images/figures: their content is NOT in the text",
    "table_like_layout": "table-like lines: cell order may be lost in the extracted text",
    "possible_multi_column": "many short lines: columns may be interleaved in the extracted text",
    "very_little_text": "very little text on this page",
}


def layout_flags(pages: list[str], images: list[int] | None = None) -> dict[str, list[str]]:
    """Heuristic warnings per page (1-based keys). They do not block indexing; answers citing a flagged page say
    'check the printed manual'. Real PDFs: verify with scripts/verify_manual.py."""
    out: dict[str, list[str]] = {}
    for i, text in enumerate(pages, start=1):
        flags = []
        lines = [x.strip() for x in text.splitlines() if x.strip()]
        chars = sum(len(x) for x in lines)
        n_img = (images or [0] * len(pages))[i - 1] if images and i - 1 < len(images) else 0
        if n_img and chars < 200:
            flags.append("image_based_content")
        if 0 < chars < 15 and not n_img:
            flags.append("very_little_text")
        tabular = [x for x in lines if len(re.findall(r"\S+", x)) >= 3 and (re.search(r"\S\s{2,}\S", x)
                   or len(re.findall(r"(?<![\w.])\d+(?:[.,]\d+)?(?![\w.])", x)) >= 3)]
        if len(tabular) >= 3:
            flags.append("table_like_layout")
        if len(lines) >= 8 and sum(1 for x in lines if len(x) <= 12) / len(lines) > 0.5:
            flags.append("possible_multi_column")
        if flags:
            out[str(i)] = flags
    return out


# ------------------------------------------------------------------ extraction
def extract_pdf(data: bytes, ocr: bool = False) -> Extracted:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise IngestError("PDF_ENCRYPTED", "Encrypted PDF: export an unprotected copy first")
        pages = [(p.extract_text() or "") for p in reader.pages]
        images = []
        for p in reader.pages:
            try:
                images.append(len(p.images))
            except Exception:  # noqa: BLE001 - unusual image encodings: count unknown
                images.append(0)
    except IngestError:
        raise
    except Exception as exc:  # noqa: BLE001 - malformed PDF
        raise IngestError("PDF_UNREADABLE", f"Cannot read PDF ({type(exc).__name__})")
    ex = Extracted(pages=pages, images=images)
    if ocr and not any(p.strip() for p in pages):
        ex.pages = _ocr_pdf(data)
        ex.text_source = "ocr"
        ex.warnings.append("text came from OCR: check spelling against the printed manual")
    return ex


def _ocr_pdf(data: bytes) -> list[str]:
    try:
        import pytesseract
        from pdf2image import convert_from_bytes
    except ImportError:
        raise IngestError("OCR_UNAVAILABLE", "OCR needs pdf2image + pytesseract + tesseract (kor)")
    langs = "kor+eng" if "kor" in pytesseract.get_languages(config="") else "eng"
    return [pytesseract.image_to_string(img, lang=langs) for img in convert_from_bytes(data, dpi=200)]


def extract_text_file(text: str) -> Extracted:
    """Plain text / markdown. Pages from '<!-- page: N -->' markers or form feeds; otherwise one page."""
    text = text.replace("\r\n", "\n")
    if _PAGE_MARK.search(text) or any(_PAGE_MARK.match(x) for x in text.split("\n")):
        pages: dict[int, list[str]] = {}
        cur = None
        for line in text.split("\n"):
            m = _PAGE_MARK.match(line)
            if m:
                cur = int(m.group(1))
                pages.setdefault(cur, [])
            elif cur is not None:
                pages[cur].append(line)
        last = max(pages) if pages else 0
        return Extracted(pages=["\n".join(pages.get(i, [])) for i in range(1, last + 1)])
    if "\f" in text:
        return Extracted(pages=text.split("\f"))
    return Extracted(pages=[text])


# ------------------------------------------------------------------ cleanup + chunking
def _norm_line(s: str) -> str:
    return re.sub(r"\d+", "#", unicodedata.normalize("NFKC", s).strip().lower())



_CIRCLED = {chr(0x2460 + i): f"{i + 1}." for i in range(20)}  # ①..⑳


def _circled(text: str) -> str:
    """Round 4: NFKC turns '③' into '3', which no longer looks like a numbered step, so circled steps vanished
    from extractive answers. Keep them as '3.' list markers."""
    # round 5: only a circled number that starts a line AND is followed by a space is a step marker; '①번 버튼',
    # '①-② 단계', '①②③' are text and keep NFKC's plain digits as before
    # round 6: a line that mentions another circled number ('③ 과 ④ 를 연결합니다', '① ~ ③ 단계') is about the
    # numbered PARTS, not a step: left to NFKC as before
    def one(m):
        rest = text[m.end(): text.find("\n", m.end()) if "\n" in text[m.end():] else len(text)]
        return m.group(0) if re.search(r"[①-⑳]", rest) else m.group(1) + _CIRCLED[m.group(2)] + " "

    return re.sub(r"(?m)^([ \t]*)([①-⑳])[ \t\u00a0]+", one, text)

def clean_pages(pages: list[str]) -> list[str]:
    """Drop page-number lines and lines repeated at the top/bottom of >= 60 % of pages (headers/footers)."""
    split = [[ln.rstrip() for ln in unicodedata.normalize("NFKC", _circled(p)).split("\n")] for p in pages]
    counts: dict[str, int] = {}
    nonempty = [i for i, p in enumerate(split) if any(x.strip() for x in p)]
    for i in nonempty:
        lines = [x for x in split[i] if x.strip()]
        for x in set(lines[:2] + lines[-2:]):
            counts[_norm_line(x)] = counts.get(_norm_line(x), 0) + 1
    repeated = {k for k, v in counts.items() if len(nonempty) >= 3 and v >= 0.6 * len(nonempty)}
    out = []
    for lines in split:
        kept = [x for x in lines if x.strip() and not _PAGE_NUM.match(x) and _norm_line(x) not in repeated]
        out.append("\n".join(kept).strip())
    return out


def _heading_text(line: str) -> str:
    return re.sub(r"^#+\s*", "", line.strip())[:80]


def chunk_pages(pages: list[str]) -> list[dict[str, Any]]:
    """Chunks never cross a page; a new heading starts a new chunk; the section name carries over pages."""
    chunks: list[dict[str, Any]] = []
    section = None
    for pno, text in enumerate(pages, start=1):
        if not text.strip():
            continue
        buf: list[str] = []

        def flush():
            body = "\n".join(buf).strip()
            while body:
                part, body = body[:MAX_CHUNK], body[MAX_CHUNK:]
                if body:  # split at the last line break inside the limit
                    cut = part.rfind("\n")
                    if cut > MAX_CHUNK // 3:
                        body = part[cut + 1:] + body
                        part = part[:cut]
                chunks.append({"page_start": pno, "page_end": pno, "section": section, "content": part.strip()})
            buf.clear()

        for line in text.split("\n"):
            if _HEADING.match(line):
                if buf:
                    flush()
                section = _heading_text(line)
            buf.append(line)
        flush()
    return [c for c in chunks if c["content"]]


def injection_reason(text: str) -> str | None:
    m = _INJECTION.search(text)
    return m.group(0)[:60] if m else None


# ------------------------------------------------------------------ registration
def _event(conn, event: str, *, document_id=None, filename=None, sha=None, **detail) -> None:
    conn.execute("INSERT INTO manual_ingest_events(at, document_id, source_filename, sha256, event, detail_json) "
                 "VALUES (?,?,?,?,?,?)", (utcnow(), document_id, filename, sha, event,
                                         json.dumps(detail, ensure_ascii=False) if detail else None))


def _doc(conn, did: str) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM manual_documents WHERE id = ?", (did,)).fetchone()
    d = dict(r)
    d["missing_pages"] = json.loads(d["missing_pages"] or "[]")
    d["layout_flags"] = json.loads(d.get("layout_flags") or "{}")
    d["is_demo"] = bool(d["is_demo"])
    d["active"] = bool(d["active"])
    d["quarantined_chunks"] = conn.execute("SELECT COUNT(*) FROM manual_chunks WHERE document_id = ? AND quarantined = 1",
                                           (did,)).fetchone()[0]
    return d


def validate_meta(meta: ManualMeta) -> None:
    if meta.approval_status not in APPROVALS:
        raise IngestError("BAD_APPROVAL", f"approval_status must be one of {APPROVALS}")
    if meta.source_kind not in SOURCE_KINDS:
        raise IngestError("BAD_SOURCE_KIND", f"source_kind must be one of {SOURCE_KINDS}")
    is_demo_product = meta.product_id.upper().startswith("DEMO-")
    if meta.approval_status == "demo" and not is_demo_product:
        raise IngestError("DEMO_FOR_REAL_PRODUCT", "approval_status=demo is only for DEMO-* products")
    if meta.source_kind == "demo_fixture" and not is_demo_product:
        raise IngestError("DEMO_FOR_REAL_PRODUCT", "demo fixtures cannot be registered for a real product")
    for k in ("product_id", "model", "manual_title", "manual_version"):
        if not str(getattr(meta, k) or "").strip():
            raise IngestError("META_MISSING", f"{k} is required")
    from . import guide_search as gs

    prod = gs.by_id(meta.product_id)
    if prod is None:
        raise IngestError("UNKNOWN_PRODUCT", f"product_id '{meta.product_id}' is not in the guide catalog "
                          f"(guide_search.CATALOG); add the product there first")
    if gs.model_conflict(prod, meta.model):
        raise IngestError("MODEL_MISMATCH", f"model '{meta.model}' is not the model of {prod['product_id']} "
                          f"('{prod['model']}'); register each model under its own product_id")


def register(conn: sqlite3.Connection, meta: ManualMeta, data: bytes, filename: str, *, ocr: bool = False) -> dict[str, Any]:
    """Index one manual. Returns {document, result: indexed|duplicate|ocr_required|no_text, ...}."""
    validate_meta(meta)
    sha = hashlib.sha256(data).hexdigest()
    name = Path(filename).name
    if meta.expected_sha256 and meta.expected_sha256.lower() != sha:
        with write_transaction(conn):
            _event(conn, "sha_mismatch", filename=name, sha=sha, expected=meta.expected_sha256)
        raise IngestError("SHA_MISMATCH", "File does not match the sha256 in the manifest")
    existing = conn.execute("SELECT id FROM manual_documents WHERE sha256 = ?", (sha,)).fetchone()
    if existing:
        with write_transaction(conn):
            _event(conn, "duplicate", document_id=existing["id"], filename=name, sha=sha)
        return {"result": "duplicate", "document": _doc(conn, existing["id"])}
    if name.lower().endswith(".pdf") or data[:5] == b"%PDF-":
        ex = extract_pdf(data, ocr=ocr)
    else:
        try:
            ex = extract_text_file(data.decode("utf-8-sig"))
        except UnicodeDecodeError:
            raise IngestError("NOT_UTF8", "Text manuals must be UTF-8")
    pages = clean_pages(ex.pages)
    missing = [i for i, p in enumerate(pages, start=1) if not p.strip()]
    flags = layout_flags(pages, ex.images)
    if flags:
        ex.warnings.append("layout warnings on pages " + ", ".join(flags) + " - check those pages against the printed manual")
    from . import guide_search as gs

    model = gs.by_id(meta.product_id)["model"]  # canonical catalog spelling (validate_meta checked it is the same model)
    chunks = chunk_pages(pages)
    status = "indexed" if chunks else ("ocr_required" if name.lower().endswith(".pdf") and not ocr else "no_text")
    did = uuid.uuid4().hex
    now = utcnow()
    is_demo = meta.product_id.upper().startswith("DEMO-") or meta.approval_status == "demo"
    with write_transaction(conn):
        prev = conn.execute("SELECT * FROM manual_documents WHERE product_id = ? AND model = ? AND manual_title = ? "
                            "AND active = 1", (meta.product_id, model, meta.manual_title)).fetchone()
        # only an approved (or DEMO) indexed file replaces the active version; pending waits for approval
        becomes_active = status == "indexed" and meta.approval_status in ("approved", "demo")
        older = False
        if prev is not None and becomes_active and meta.revision_date and prev["revision_date"] \
                and meta.revision_date < prev["revision_date"]:
            becomes_active, older = False, True
        conn.execute(
            """INSERT INTO manual_documents(id, product_id, model, manual_title, manual_version, revision_date, language,
               source_kind, source_filename, sha256, approval_status, is_demo, active, status, text_source, page_count,
               text_page_count, missing_pages, chunk_count, created_at, indexed_at, layout_flags)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (did, meta.product_id, model, meta.manual_title, meta.manual_version, meta.revision_date, meta.language,
             meta.source_kind, name, sha, meta.approval_status, 1 if is_demo else 0, 1 if becomes_active else 0, status,
             ex.text_source if chunks else None, len(pages), len(pages) - len(missing), json.dumps(missing),
             len(chunks), now, now if chunks else None, json.dumps(flags) if flags else None))
        quarantined = 0
        for i, c in enumerate(chunks):
            reason = injection_reason(c["content"])
            quarantined += 1 if reason else 0
            conn.execute("INSERT INTO manual_chunks(document_id, chunk_index, page_start, page_end, section, content, "
                         "quarantined, quarantine_reason) VALUES (?,?,?,?,?,?,?,?)",
                         (did, i, c["page_start"], c["page_end"], c["section"], c["content"], 1 if reason else 0, reason))
        if prev is not None and becomes_active:
            conn.execute("UPDATE manual_documents SET active = 0, superseded_by = ?, deactivated_at = ? WHERE id = ?",
                         (did, now, prev["id"]))
            _event(conn, "superseded", document_id=prev["id"], filename=prev["source_filename"], sha=prev["sha256"],
                   by=did, old_version=prev["manual_version"], new_version=meta.manual_version)
        _event(conn, status if not older else "older_version_kept_inactive", document_id=did, filename=name, sha=sha,
               pages=len(pages), chunks=len(chunks), missing_pages=missing, quarantined=quarantined,
               warnings=ex.warnings)
        if quarantined:
            _event(conn, "quarantined_chunks", document_id=did, filename=name, sha=sha, count=quarantined)
    return {"result": status, "document": _doc(conn, did), "warnings": ex.warnings,
            "replaced": prev["id"] if prev is not None and becomes_active else None, "older_version": older}


def set_approval(conn, document_id: str, approval_status: str) -> dict[str, Any]:
    """Approving an indexed document makes it the active version (the previous one is kept, deactivated)."""
    if approval_status not in APPROVALS:
        raise IngestError("BAD_APPROVAL", f"approval_status must be one of {APPROVALS}")
    with write_transaction(conn):
        r = conn.execute("SELECT * FROM manual_documents WHERE id = ?", (document_id,)).fetchone()
        if r is None:
            raise IngestError("NOT_FOUND", "document not found")
        validate_meta(ManualMeta(r["product_id"], r["model"], r["manual_title"], r["manual_version"],
                                 source_kind=r["source_kind"], approval_status=approval_status))
        conn.execute("UPDATE manual_documents SET approval_status = ? WHERE id = ?", (approval_status, document_id))
        _event(conn, "approval_changed", document_id=document_id, filename=r["source_filename"], sha=r["sha256"],
               old=r["approval_status"], new=approval_status)
        now = utcnow()
        if approval_status in ("approved", "demo") and r["status"] == "indexed" and not r["active"]:
            prev = conn.execute("SELECT * FROM manual_documents WHERE product_id = ? AND model = ? AND manual_title = ? "
                                "AND active = 1 AND id != ?", (r["product_id"], r["model"], r["manual_title"],
                                                               document_id)).fetchone()
            if prev is None or not (r["revision_date"] and prev["revision_date"] and r["revision_date"] < prev["revision_date"]):
                conn.execute("UPDATE manual_documents SET active = 1, deactivated_at = NULL WHERE id = ?", (document_id,))
                if prev is not None:
                    conn.execute("UPDATE manual_documents SET active = 0, superseded_by = ?, deactivated_at = ? WHERE id = ?",
                                 (document_id, now, prev["id"]))
                    _event(conn, "superseded", document_id=prev["id"], by=document_id)
        if approval_status in ("rejected", "pending") and r["active"]:
            conn.execute("UPDATE manual_documents SET active = 0, deactivated_at = ? WHERE id = ?", (now, document_id))
    return _doc(conn, document_id)


def deactivate(conn, document_id: str) -> dict[str, Any]:
    with write_transaction(conn):
        conn.execute("UPDATE manual_documents SET active = 0, deactivated_at = ? WHERE id = ?", (utcnow(), document_id))
        _event(conn, "deactivated", document_id=document_id)
    return _doc(conn, document_id)
