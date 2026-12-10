"""Source navigation and version comparison for the user-guide RAG (Task 3 P1-2).

* page_text: the indexed text of one manual page (what the citation points at), quarantined lines marked.
* compare: line-level differences per section between two versions of the SAME product's manual — so a
  reviewer can see what changed (e.g. a button hold time) before approving the new version.
Both return manual text as quoted data only; nothing here interprets or follows it.
"""
from __future__ import annotations

import difflib
import sqlite3
from typing import Any

from .. import errors
from ..errors import ApiError


def _doc(conn: sqlite3.Connection, document_id: str):
    d = conn.execute("SELECT id, product_id, model, manual_title, manual_version, revision_date, approval_status, "
                     "active, is_demo, status, page_count, missing_pages FROM manual_documents WHERE id = ?",
                     (document_id,)).fetchone()
    if d is None:
        raise ApiError(404, errors.NOT_FOUND, "Manual not found")
    return d


def page_text(conn: sqlite3.Connection, document_id: str, page: int) -> dict[str, Any]:
    d = _doc(conn, document_id)
    if page < 1 or (d["page_count"] and page > d["page_count"]):
        raise ApiError(404, errors.NOT_FOUND, f"Page {page} is outside this manual (1..{d['page_count']})")
    rows = conn.execute("SELECT section, content, quarantined, quarantine_reason FROM manual_chunks WHERE document_id = ? "
                        "AND page_start <= ? AND page_end >= ? ORDER BY chunk_index", (document_id, page, page)).fetchall()
    return {"document": dict(d), "page": page,
            "blocks": [{"section": r["section"], "text": r["content"], "quarantined": bool(r["quarantined"]),
                        "quarantine_reason": r["quarantine_reason"]} for r in rows],
            "text_available": bool(rows),
            "note": "Indexed text of the page (headers/footers removed). Quarantined text is never used for answers."}


def _sections(conn: sqlite3.Connection, document_id: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT section, page_start, content FROM manual_chunks WHERE document_id = ? ORDER BY chunk_index",
                          (document_id,)).fetchall():
        key = (r["section"] or "(no section)").strip()
        s = out.setdefault(key, {"page": r["page_start"], "lines": []})
        s["lines"] += [x.strip() for x in r["content"].split("\n") if x.strip() and not x.lstrip().startswith("#")]
    return out


def compare(conn: sqlite3.Connection, from_id: str, to_id: str) -> dict[str, Any]:
    a, b = _doc(conn, from_id), _doc(conn, to_id)
    if a["product_id"] != b["product_id"] or (a["model"] or "") != (b["model"] or ""):
        raise ApiError(422, errors.VALIDATION_ERROR, "Only versions of the same product and model can be compared")
    sa, sb = _sections(conn, from_id), _sections(conn, to_id)
    changes = []
    for sec in list(dict.fromkeys(list(sa) + list(sb))):
        la, lb = sa.get(sec, {}).get("lines", []), sb.get(sec, {}).get("lines", [])
        if la == lb:
            continue
        removed = [x for x in difflib.ndiff(la, lb) if x.startswith("- ")]
        added = [x for x in difflib.ndiff(la, lb) if x.startswith("+ ")]
        changes.append({"section": sec, "kind": "added" if not la else ("removed" if not lb else "changed"),
                        "from_page": sa.get(sec, {}).get("page"), "to_page": sb.get(sec, {}).get("page"),
                        "removed": [x[2:] for x in removed][:20], "added": [x[2:] for x in added][:20]})
    return {"from": dict(a), "to": dict(b), "changes": changes, "changed_sections": len(changes),
            "note": "Line differences of the indexed text. Review before approving a new version."}


def outline(conn: sqlite3.Connection, document_id: str) -> dict[str, Any]:
    """Document title/version and its sections with the page each starts on (pages that have indexed text only),
    for opening a registered document on the HUD."""
    d = _doc(conn, document_id)
    rows = conn.execute("SELECT section, MIN(page_start) page, MIN(chunk_index) ci FROM manual_chunks WHERE document_id = ? "
                        "AND quarantined = 0 GROUP BY section ORDER BY ci", (document_id,)).fetchall()
    pages = [r[0] for r in conn.execute("SELECT DISTINCT page_start FROM manual_chunks WHERE document_id = ? AND "
                                        "quarantined = 0 ORDER BY page_start", (document_id,)).fetchall()]
    return {"manual": {k: d[k] for k in ("id", "product_id", "manual_title", "manual_version", "revision_date",
                                           "approval_status", "is_demo", "active")},
            "sections": [{"section": r["section"] or "", "page": r["page"]} for r in rows], "text_pages": pages}
