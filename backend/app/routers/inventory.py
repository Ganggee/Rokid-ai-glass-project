"""Inventory API (Task 1)."""
from __future__ import annotations

import json
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from .. import errors
from ..config import Settings
from ..deps import get_conn, get_settings, require_token
from ..errors import ApiError
from ..schemas import (
    ErrorResponse, ImportCommitRequest, ImportPreview, OperationStatus, ParseCommandRequest, ParsedCommand,
    Product, ProductList, ResolveCodeRequest, ResolveResult, TransactionList, UseRequest, UseResponse,
)
from ..services import excel_sync, image_recognition, inventory_ops, inventory_service as inv
from ..services.image_io import read_image_from_request

router = APIRouter(prefix="/api/v1/inventory", tags=["inventory"], dependencies=[Depends(require_token)],
                   responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse}})


@router.get("/connection-check")
def connection_check(request: Request, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Authenticated, read-only round trip for the glasses' connection badge (Task 1 P0-A).
    A 200 here proves: network path, TLS, bearer token and a SQLite read all work. Never writes."""
    from ..db import utcnow
    from ..main import APP_VERSION

    products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    xs = excel_sync.status(conn, settings.inventory_xlsx_path, settings)
    excel = {"enabled": xs.get("enabled", False), "state": xs.get("state"),
             "reason_text": xs.get("reason_text") or excel_sync.reason_text(xs.get("state", "disabled"), {}, False),
             "pending_export": xs.get("pending_export", False),
             "change_seq": xs.get("change_seq"), "exported_seq": xs.get("exported_seq"),
             "content_not_preserved": bool(xs.get("notice"))}
    return {"ok": True, "server_time": utcnow(), "version": APP_VERSION, "products": products, "excel_sync": excel}


@router.get("/products", response_model=ProductList)
def list_products(query: Optional[str] = Query(default=None, max_length=100), limit: int = Query(50, ge=1, le=200),
                  conn=Depends(get_conn)):
    items = inv.search_products(conn, query, limit)
    return {"items": items, "count": len(items)}


@router.get("/products/{product_id}", response_model=Product, responses={404: {"model": ErrorResponse}})
def get_product(product_id: str, conn=Depends(get_conn)):
    return inv.get_product(conn, product_id)


@router.post("/use", response_model=UseResponse,
             responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}})
def use(body: UseRequest, request: Request, conn=Depends(get_conn)):
    """Decrement stock after explicit user confirmation. Idempotent per `idempotency_key`:
    resending the same key returns the original result with `replayed: true`."""
    result = inv.use_stock(conn, product_id=body.product_id, quantity=body.quantity,
                           idempotency_key=body.idempotency_key, confirmed=body.confirmed,
                           client_timestamp=body.client_timestamp, source=body.source, note=body.note)
    request.app.state.excel_notify()  # Excel export runs in the background; never blocks or fails this request
    return result


@router.get("/operations/{idempotency_key}", response_model=OperationStatus)
def operation(idempotency_key: str, conn=Depends(get_conn)):
    """Check whether a /use request with this key was applied (use after a network error
    instead of blindly re-sending)."""
    return inv.operation_status(conn, idempotency_key)


@router.get("/transactions", response_model=TransactionList)
def transactions(product_id: Optional[str] = None, limit: int = Query(50, ge=1, le=500), conn=Depends(get_conn)):
    items = inv.list_transactions(conn, product_id, limit)
    return {"items": items, "count": len(items)}


@router.post("/resolve-code", response_model=ResolveResult)
def resolve_code(body: ResolveCodeRequest, conn=Depends(get_conn)):
    result = inv.resolve_code(conn, body.code, body.code_type)
    inv.record_recognition(conn, "code_lookup", result["status"] if result["status"] == "matched" else "none")
    return result


@router.post("/resolve-image", response_model=ResolveResult,
             openapi_extra={"requestBody": {"content": {
                 "multipart/form-data": {"schema": {"type": "object", "properties": {"file": {"type": "string", "format": "binary"}}}},
                 "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
                 "application/json": {"schema": {"type": "object", "properties": {"image_base64": {"type": "string"}}}},
             }}})
async def resolve_image(request: Request, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Product photo -> QR/barcode match, or OCR-based candidates, or `unrecognized`. Never changes stock."""
    image = await read_image_from_request(request, settings.max_upload_bytes)
    return image_recognition.resolve_image(conn, image.raw, ocr_enabled=settings.ocr_enabled, ocr_lang=settings.ocr_lang,
                                           settings=settings)


@router.get("/recognition-capabilities")
def recognition_capabilities(settings: Settings = Depends(get_settings)):
    """Which recognition stages are usable on this server (QR -> OCR languages -> Vision provider)."""
    return image_recognition.capabilities(settings)


class RecognitionFeedback(BaseModel):
    method: Literal["qr", "barcode", "ocr", "vision", "manual"]
    outcome: Literal["selected", "rejected", "manual_fallback"]
    product_id: Optional[str] = Field(default=None, max_length=128)


@router.post("/recognition-feedback", status_code=201)
def recognition_feedback(body: RecognitionFeedback, conn=Depends(get_conn)):
    """What the wearer did with a recognition result (picked a candidate, rejected, fell back to the list).
    Feeds recognition-stats for the PoC report. Never changes stock."""
    inv.record_recognition(conn, body.method, "user_" + body.outcome)
    return {"recorded": True, "kind": body.method, "outcome": "user_" + body.outcome}


@router.get("/recognition-stats")
def recognition_stats(conn=Depends(get_conn)):
    return inv.recognition_stats(conn)


@router.post("/parse-command", response_model=ParsedCommand)
def parse_command(body: ParseCommandRequest, conn=Depends(get_conn)):
    """Turn recognized speech or typed text into a structured command. Never writes."""
    return inv.parse_command(conn, body.text)


@router.post("/import/preview", response_model=ImportPreview)
async def import_preview(file: UploadFile = File(...), column_mapping: Optional[str] = Form(default=None),
                         sheet: Optional[str] = Form(default=None),
                         settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Validate a .csv/.xlsx file and store a preview batch. Does not change products or stock."""
    content = await file.read()
    if len(content) > settings.max_upload_bytes:
        raise ApiError(413, errors.PAYLOAD_TOO_LARGE, "File too large")
    mapping = None
    if column_mapping:
        try:
            mapping = json.loads(column_mapping)
            assert isinstance(mapping, dict)
        except (ValueError, AssertionError):
            raise ApiError(422, errors.VALIDATION_ERROR, "column_mapping must be a JSON object {field: header}")
    return inv.preview_import(conn, file.filename or "upload.csv", content, mapping, sheet)


@router.post("/import/commit")
def import_commit(body: ImportCommitRequest, request: Request, conn=Depends(get_conn)):
    """Apply a previewed batch explicitly. `seed` never overwrites existing stock."""
    report = inv.commit_import(conn, body.batch_id, body.mode, body.skip_invalid_rows, source="import_api")
    request.app.state.excel_notify()
    return report


class ExcelSyncRequest(BaseModel):
    dry_run: bool = Field(default=True, description="true = preview the merge plan only (no DB or file change)")
    confirmed: bool = Field(default=False, description="must be true when dry_run=false")


@router.post("/excel-sync")
def excel_sync_run(body: ExcelSyncRequest = Body(default=ExcelSyncRequest()), settings: Settings = Depends(get_settings),
                   conn=Depends(get_conn)):
    """Merge external Excel edits into SQLite (3-way, baseline = export snapshot) and export the current stock.
    dry_run (default) returns the plan only."""
    path = excel_sync.require_enabled(settings)
    if not body.dry_run:
        excel_sync.check_confirmed(body.confirmed)
    return excel_sync.sync_once(conn, path, apply=True, policy=settings.inventory_xlsx_merge_policy, dry_run=body.dry_run)


class ExcelResolveRequest(BaseModel):
    action: Literal["discard_file", "apply_file_values"] = Field(
        description="discard_file: back up the file and re-export DB values over it. "
        "apply_file_values: take every valid row of the file as the absolute value (adjust transactions), then export.")
    dry_run: bool = Field(default=False, description="true = show what would happen, change nothing")
    confirmed: bool = Field(default=False, description="must be true unless dry_run")


@router.post("/excel-sync/resolve")
def excel_sync_resolve(body: ExcelResolveRequest, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Explicit operator resolution when the safe merge stopped (blocked / needs_review)."""
    path = excel_sync.require_enabled(settings)
    backup_dir = settings.database_path.parent / "excel_backups"
    return excel_sync.resolve(conn, path, body.action, confirmed=body.confirmed, backup_dir=backup_dir, dry_run=body.dry_run)


@router.get("/excel-sync/status")
def excel_sync_status(settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    return excel_sync.status(conn, settings.inventory_xlsx_path, settings)


@router.post("/excel-sync/acknowledge-notice")
def excel_sync_ack(settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Clear the 'content not preserved' notice after the operator has read it (the backup copy stays)."""
    excel_sync.require_enabled(settings)
    return excel_sync.acknowledge_notice(conn)


# ---------------------------------------------------------------- Task 1 P1-C: count / low stock / expiry / LOT / report
class StockCountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: str = Field(min_length=1, max_length=128)
    counted_qty: int = Field(ge=0, le=1_000_000, description="what the wearer physically counted")
    expected_stock: int = Field(ge=0, description="the stock shown when counting started; mismatch -> 409 STOCK_CHANGED_SINCE_VIEW")
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.:\-]+$")
    confirmed: bool = Field(description="true only after the HUD showed the difference and the wearer confirmed")
    client_timestamp: Optional[str] = Field(default=None, max_length=64)
    note: Optional[str] = Field(default=None, max_length=200)
    receipt: bool = False


@router.post("/stock-count", responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse},
                                       409: {"model": ErrorResponse}})
def stock_count(body: StockCountRequest, request: Request, conn=Depends(get_conn)):
    """Count mode: counted -> difference -> confirm -> one 'adjust' transaction (source stock_count).
    Difference 0 writes nothing (status no_change). Idempotent per key."""
    if body.receipt and body.counted_qty <= body.expected_stock:
        raise ApiError(422, errors.VALIDATION_ERROR, "Receipt quantity must be greater than zero")
    r = inventory_ops.stock_count(conn, product_id=body.product_id, counted_qty=body.counted_qty,
                                  expected_stock=body.expected_stock, idempotency_key=body.idempotency_key,
                                  confirmed=body.confirmed, note=body.note, client_timestamp=body.client_timestamp,
                                  source="aiui_qr_receipt" if body.receipt else "stock_count")
    if r["status"] == "adjusted" and not r["replayed"]:
        request.app.state.excel_notify()
    return r


class ThresholdRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    low_stock_threshold: Optional[int] = Field(ge=0, le=1_000_000, description="alert when stock <= this; null = off")


@router.put("/products/{product_id}/low-stock-threshold", response_model=Product,
            responses={404: {"model": ErrorResponse}})
def put_threshold(product_id: str, body: ThresholdRequest, conn=Depends(get_conn)):
    """Server-only setting (not an Excel column). Never changes stock."""
    return inventory_ops.set_low_stock_threshold(conn, product_id, body.low_stock_threshold)


@router.get("/products/{product_id}/status", responses={404: {"model": ErrorResponse}})
def product_status(product_id: str, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Product + low-stock flag + expiry status (expired / expiring_soon / ok / none / unparsed) for the HUD."""
    return inventory_ops.product_status(conn, product_id, settings.expiry_warning_days)


@router.get("/alerts")
def get_alerts(settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Low stock (stock <= threshold) and expiry within EXPIRY_WARNING_DAYS (or already expired)."""
    return inventory_ops.alerts(conn, settings.expiry_warning_days)


@router.get("/lots/{lot_no}")
def get_lot(lot_no: str, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Which product row carries this LOT (single LOT per product row; no per-LOT stock)."""
    return inventory_ops.lot_lookup(conn, lot_no, settings.expiry_warning_days)


@router.get("/report")
def get_report(days: int = Query(default=30, ge=1, le=365), settings: Settings = Depends(get_settings),
               conn=Depends(get_conn)):
    """PoC report: transactions by type/source, stock counts, alerts, recognition outcomes and wearer choices."""
    return inventory_ops.report(conn, settings.expiry_warning_days, days)


# ---------------------------------------------------------------- Task 1 P0-B: device evidence log
class DeviceReportRequest(BaseModel):
    kind: Literal["connection", "camera", "speech", "keys", "display", "ai", "note"]
    outcome: Literal["ok", "fail", "partial"]
    client: Optional[str] = Field(default=None, max_length=60,
                                  description="self-declared, e.g. 'aiui-agent 0.2.0 rv101' or 'simulator'")
    detail: dict = Field(default_factory=dict, description="<= 4 KB JSON; speech 'transcript' truncated to 100 chars")


@router.post("/device-reports", status_code=201)
def device_report_add(body: DeviceReportRequest, conn=Depends(get_conn)):
    """Store one on-device check result (evidence for the device checklist). Never touches stock."""
    from ..services import device_reports

    return device_reports.add_report(conn, body.kind, body.outcome, body.detail, body.client)


@router.get("/device-reports")
def device_report_list(kind: Optional[str] = Query(default=None, max_length=20), limit: int = Query(50, ge=1, le=500),
                       conn=Depends(get_conn)):
    from ..services import device_reports

    items = device_reports.list_reports(conn, kind, limit)
    return {"items": items, "count": len(items)}


@router.post("/diagnostics/photo",
             openapi_extra={"requestBody": {"content": {
                 "multipart/form-data": {"schema": {"type": "object", "properties": {"file": {"type": "string", "format": "binary"}}}},
                 "application/json": {"schema": {"type": "object", "properties": {"image_base64": {"type": "string"}}}},
             }}})
async def diagnostics_photo(request: Request, settings: Settings = Depends(get_settings), conn=Depends(get_conn)):
    """Camera check: report the uploaded photo's real format, size and decodable codes. The photo is NOT stored.
    Optional headers: X-Client (self-declared device label), X-Client-Mime / X-Client-Bytes (what the page saw)."""
    from ..services import device_reports

    image = await read_image_from_request(request, settings.max_upload_bytes)
    meta = {k: request.headers.get(h) for k, h in (("mime_type", "x-client-mime"), ("bytes", "x-client-bytes"),
                                                    ("mode", "x-client-mode")) if request.headers.get(h)}
    return device_reports.photo_diagnostics(image, request.headers.get("x-client"), meta, conn)
