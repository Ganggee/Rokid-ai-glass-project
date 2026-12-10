"""Medical-device user guide RAG API (Task 3). Answers only from registered, approved manuals."""
from __future__ import annotations

import json

from typing import Optional

from fastapi import APIRouter, Depends, Path as ApiPath, Query

from ..config import Settings
from ..deps import get_conn, get_settings, require_token
from ..schemas import ErrorResponse, GuideAskIn, GuideSearchIn
from ..services import guide_answer, guide_search, guide_tools

router = APIRouter(prefix="/api/v1/guides", tags=["guides"], dependencies=[Depends(require_token)],
                   responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse}})


@router.get("/health")
def health(settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Index and generator state. llm.available=false -> extractive answers (manual lines only)."""
    docs = conn.execute("SELECT status, approval_status, active, is_demo, COUNT(*) n FROM manual_documents "
                        "GROUP BY status, approval_status, active, is_demo").fetchall()
    searchable = conn.execute(f"SELECT COUNT(*) FROM manual_documents d WHERE {guide_search.SEARCHABLE}").fetchone()[0]
    real = conn.execute(f"SELECT COUNT(*) FROM manual_documents d WHERE {guide_search.SEARCHABLE} AND d.is_demo = 0").fetchone()[0]
    chunks = conn.execute("SELECT COUNT(*), SUM(quarantined) FROM manual_chunks").fetchone()
    return {"searchable_documents": searchable, "approved_real_documents": real,
            "chunks": chunks[0] or 0, "quarantined_chunks": chunks[1] or 0,
            "documents_by_state": [dict(r) for r in docs], "search": "keyword-bm25 (no model needed)",
            "llm": guide_answer.llm_status(settings), "ocr_on_import": settings.guide_ocr,
            "note": "DEMO documents describe a virtual device only." if real == 0 else None}


@router.get("/products")
def products(conn=Depends(get_conn)):
    """Known products; has_approved_manual=false -> '승인된 문서 없음' (no usage answers)."""
    return {"items": guide_search.products(conn)}


@router.get("/manuals")
def manuals(product_id: Optional[str] = None, include_inactive: bool = False, conn=Depends(get_conn)):
    """Registered documents and versions (no file paths). Inactive = superseded / pending / rejected."""
    sql = ("SELECT id, product_id, model, manual_title, manual_version, revision_date, language, source_kind, "
           "source_filename, sha256, approval_status, is_demo, active, superseded_by, status, text_source, page_count, "
           "text_page_count, missing_pages, layout_flags, chunk_count, indexed_at FROM manual_documents")
    where, args = [], []
    if product_id:
        where.append("product_id = ?")
        args.append(product_id.upper())
    if not include_inactive:
        where.append("active = 1")
    rows = conn.execute(sql + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY product_id, revision_date DESC",
                        args).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["missing_pages"] = json.loads(d["missing_pages"] or "[]")
        d["layout_flags"] = json.loads(d["layout_flags"] or "{}")  # pages whose extracted text may be incomplete
        items.append(d)
    return {"items": items}


@router.post("/search")
def search(body: GuideSearchIn, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Relevant chunks with document title, version, page and excerpt (one product; active approved docs)."""
    return guide_answer.search_only(conn, settings, body.question, product_id=body.product_id, model=body.model,
                                    version=body.manual_version, limit=body.limit)


@router.post("/ask")
def ask(body: GuideAskIn, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Grounded answer: steps copied from (or checked against) the manual, with page citations and safety notes.
    answerable=false with a reason when the product is unclear, has no approved manual, the manual does not
    cover it, or the question is medical / unsafe."""
    return guide_answer.ask(conn, settings, body.question, product_id=body.product_id, model=body.model,
                            version=body.manual_version, use_llm=body.use_llm)


@router.get("/manuals/{document_id}/pages/{page}")
def manual_page(document_id: str, page: int = ApiPath(ge=1, le=5000), conn=Depends(get_conn)):
    """The indexed text of one cited page (source navigation from the HUD 'source' screen or the PC)."""
    return guide_tools.page_text(conn, document_id, page)


@router.get("/manuals/{document_id}/outline")
def manual_outline(document_id: str, conn=Depends(get_conn)):
    """Sections and text pages of one registered document (HUD document view)."""
    return guide_tools.outline(conn, document_id)


@router.get("/compare")
def compare(from_id: str = Query(..., max_length=64), to_id: str = Query(..., max_length=64), conn=Depends(get_conn)):
    """Section-level line differences between two versions of the same product's manual."""
    return guide_tools.compare(conn, from_id, to_id)
