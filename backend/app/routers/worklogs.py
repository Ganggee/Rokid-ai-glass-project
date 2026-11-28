"""Field voice & photo work log API (Task 4). All endpoints need the bearer token (single-user PoC)."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import FileResponse, Response

from .. import errors
from ..config import Settings
from ..deps import get_conn, get_settings, require_token
from ..errors import ApiError
from ..schemas import (
    ErrorResponse, StructureIn, TranscriptIn, WorklogConfirm, WorklogCreate, WorklogDelete, WorklogDraftUpdate,
    WorklogPatch, WorklogPhotoRemove,
)
from ..services import worklog_export, worklog_llm
from ..services import worklog_service as svc
from ..services.image_io import read_image_from_request

router = APIRouter(prefix="/api/v1/worklogs", tags=["worklogs"], dependencies=[Depends(require_token)],
                   responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}})


def _check_date(d: Optional[str], settings: Settings) -> None:
    if not d:
        return
    try:
        v = date.fromisoformat(d)
    except ValueError:
        raise ApiError(422, errors.VALIDATION_ERROR, "work_date must be a real YYYY-MM-DD date")
    if v > svc.today(settings) + timedelta(days=1):
        raise ApiError(422, errors.VALIDATION_ERROR, "work_date is in the future")


@router.get("/capabilities")
def capabilities(settings: Settings = Depends(get_settings)):
    """What the server can do: rules structuring (always), optional AI provider, limits, retention."""
    from ..services import worklog_vision

    return {"rules": True, "llm": worklog_llm.status(settings), "photo_ai": worklog_vision.status(settings),
            "max_photos": settings.worklog_max_photos,
            "max_photo_mb": settings.worklog_max_photo_bytes // (1024 * 1024),
            "retention": {"photo_days": settings.worklog_photo_retention_days,
                          "draft_ttl_hours": settings.worklog_draft_ttl_hours,
                          "deleted_keep_days": settings.worklog_deleted_keep_days},
            "timezone": settings.app_timezone, "is_demo_default": settings.worklog_is_demo,
            "audio_stored": False, "location_collected": False}


@router.get("/export")
def export(format: str = Query("csv"), date_from: Optional[str] = None, date_to: Optional[str] = None,
           product: Optional[str] = None, work_type: Optional[str] = None,
           include_photos: bool = Query(True, description="zip only"),
           settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Confirmed logs only. csv (UTF-8 BOM) | xlsx | zip (csv + xlsx + photos/) | pdf (optional reportlab)."""
    worklog_export.check_format(format)
    logs = svc.list_logs(conn, date_from=date_from, date_to=date_to, product=product, work_type=work_type, limit=5000)
    data = worklog_export.rows(conn, logs)
    stamp = svc.today(settings).isoformat()
    if format == "csv":
        body, mime = worklog_export.to_csv(data), "text/csv; charset=utf-8"
    elif format == "xlsx":
        body, mime = worklog_export.to_xlsx(data), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif format == "zip":
        body, mime = worklog_export.to_zip(conn, settings, data, include_photos), "application/zip"
    else:
        body, mime = worklog_export.to_pdf(data), "application/pdf"
    return Response(body, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="worklogs-{stamp}.{format}"', "Cache-Control": "no-store"})


@router.post("/purge")
def purge(dry_run: bool = Query(True), settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Apply the retention policy: expired drafts, soft-deleted logs past the keep window, old photo files."""
    return svc.purge(conn, settings, dry_run=dry_run)


@router.post("", status_code=201)
def create(body: WorklogCreate = Body(default=WorklogCreate()), settings: Settings = Depends(get_settings),
           conn=Depends(get_conn)):
    """Start a DRAFT (not a record). Same client_draft_id on a retry returns the same draft."""
    _check_date(body.work_date, settings)
    return svc.create_draft(conn, settings, **body.model_dump())


@router.get("")
def list_worklogs(date_from: Optional[str] = None, date_to: Optional[str] = None, product: Optional[str] = None,
                  work_type: Optional[str] = None, q: Optional[str] = Query(None, max_length=100),
                  status: Literal["confirmed", "draft", "deleted"] = "confirmed",
                  limit: int = Query(50, ge=1, le=500), conn=Depends(get_conn)):
    items = svc.list_logs(conn, date_from=date_from, date_to=date_to, product=product, work_type=work_type, q=q,
                          status=status, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/{wid}")
def get_one(wid: str, conn=Depends(get_conn)):
    return svc.get(conn, wid)


@router.patch("/{wid}/draft")
def update_draft(wid: str, body: WorklogDraftUpdate, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    _check_date(body.work_date, settings)
    return svc.update_draft(conn, wid, body.model_dump(exclude_unset=True))


@router.post("/{wid}/photos", status_code=201)
async def add_photo(wid: str, request: Request,
                    captured_at: Optional[str] = Query(None, max_length=40, description="client clock when taken"),
                    source: Literal["glasses", "admin"] = "glasses",
                    settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """JPEG/PNG/WEBP (multipart 'file', raw image/*, or JSON base64). Decoded and re-encoded (EXIF/GPS removed).
    The same bytes twice -> the existing photo with duplicate=true. Max WORKLOG_MAX_PHOTOS per log."""
    image = await read_image_from_request(request, settings.worklog_max_photo_bytes)
    return svc.add_photo(conn, settings, wid, image, captured_at=captured_at, source=source)


@router.get("/{wid}/photos/{pid}", response_class=FileResponse)
def get_photo(wid: str, pid: str, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    return FileResponse(svc.photo_file(conn, settings, wid, pid), media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})


@router.delete("/{wid}/photos/{pid}")
def remove_photo(wid: str, pid: str, body: WorklogPhotoRemove = Body(default=WorklogPhotoRemove()),
                 settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    return svc.remove_photo(conn, settings, wid, pid, confirmed=body.confirmed, reason=body.reason)


@router.post("/{wid}/transcribe-text")
def transcribe_text(wid: str, body: TranscriptIn, conn=Depends(get_conn)):
    """Store the STT text (raw) and the person's corrections (edited) on the draft. Audio is never uploaded."""
    return svc.set_transcript(conn, wid, raw=body.raw_transcript, edited=body.edited_transcript,
                              method=body.transcription_method)


@router.post("/{wid}/structure")
def structure(wid: str, body: StructureIn = Body(default=StructureIn()), settings: Settings = Depends(get_settings),
              conn=Depends(get_conn)):
    """Preview only (not saved as a work log): observations / completed / follow-up / unclear, uncertain fields."""
    return svc.structure_preview(conn, settings, wid, mode=body.mode, llm_text=body.llm_text,
                                 analyze_photos=body.analyze_photos)


@router.post("/{wid}/confirm")
def confirm(wid: str, body: WorklogConfirm, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """The only way to create the record. Idempotent per idempotency_key (retry after a lost response = 1 record)."""
    _check_date(body.structured.work_date, settings)
    return svc.confirm(conn, settings, wid, idempotency_key=body.idempotency_key, confirmed=body.confirmed,
                       structured=body.structured.model_dump())


@router.patch("/{wid}")
def patch(wid: str, body: WorklogPatch, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Edit a confirmed log (base_version = optimistic lock). The change is kept in /revisions."""
    _check_date(body.changes.work_date, settings)
    return svc.patch(conn, settings, wid, base_version=body.base_version, confirmed=body.confirmed,
                     changes=body.changes.model_dump(exclude_unset=True), edited_transcript=body.edited_transcript,
                     note=body.note)


@router.get("/{wid}/revisions")
def revisions(wid: str, conn=Depends(get_conn)):
    return {"items": svc.revisions(conn, wid)}


@router.delete("/{wid}")
def delete(wid: str, body: WorklogDelete, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    return svc.delete(conn, settings, wid, confirmed=body.confirmed, hard=body.hard, reason=body.reason)
