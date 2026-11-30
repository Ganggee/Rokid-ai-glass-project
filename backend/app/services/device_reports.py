"""Evidence log for on-device checks (Task 1 P0-B).

The glasses' diagnostics page posts what actually happened on the device (connection latency,
camera photo format/size, raw speech transcript, key codes, display check). These rows are the
evidence for SIMULATOR / RV101 results in docs/task1-device-checklist.md. The `client` value is
self-declared by the page and is not proof of which device sent it.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .. import errors
from ..db import utcnow
from ..errors import ApiError
from .qr_reader import decode_codes

KINDS = ("connection", "camera", "speech", "keys", "display", "ai", "note")
OUTCOMES = ("ok", "fail", "partial")
MAX_DETAIL_BYTES = 4096
MAX_TRANSCRIPT = 100


def add_report(conn: sqlite3.Connection, kind: str, outcome: str, detail: dict[str, Any], client: str | None) -> dict[str, Any]:
    if kind not in KINDS:
        raise ApiError(422, errors.VALIDATION_ERROR, f"kind must be one of {', '.join(KINDS)}")
    if outcome not in OUTCOMES:
        raise ApiError(422, errors.VALIDATION_ERROR, f"outcome must be one of {', '.join(OUTCOMES)}")
    detail = dict(detail or {})
    if isinstance(detail.get("transcript"), str) and len(detail["transcript"]) > MAX_TRANSCRIPT:
        detail["transcript"] = detail["transcript"][:MAX_TRANSCRIPT]
        detail["transcript_truncated"] = True
    blob = json.dumps(detail, ensure_ascii=False)
    if len(blob.encode("utf-8")) > MAX_DETAIL_BYTES:
        raise ApiError(413, errors.PAYLOAD_TOO_LARGE, f"detail must be <= {MAX_DETAIL_BYTES} bytes")
    now = utcnow()
    rid = conn.execute("INSERT INTO device_reports(created_at, kind, outcome, client, detail_json) VALUES (?,?,?,?,?)",
                       (now, kind, outcome, (client or "")[:60] or None, blob)).lastrowid
    return {"id": rid, "created_at": now, "kind": kind, "outcome": outcome}


def list_reports(conn: sqlite3.Connection, kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    if kind:
        rows = conn.execute("SELECT * FROM device_reports WHERE kind = ? ORDER BY id DESC LIMIT ?", (kind, limit)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM device_reports ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = {k: r[k] for k in r.keys()}
        d["detail"] = json.loads(d.pop("detail_json"))
        out.append(d)
    return out


def photo_diagnostics(image, client: str | None, client_meta: dict[str, Any] | None,
                      conn: sqlite3.Connection) -> dict[str, Any]:
    """Describe an uploaded camera photo without storing it; record the result as evidence."""
    codes = decode_codes(image.raw)
    detail = {
        "server_mime_type": image.mime_type, "width": image.width, "height": image.height,
        "bytes": len(image.raw), "sha256_prefix": hashlib.sha256(image.raw).hexdigest()[:12],
        "decoded_codes": [c["raw_value"] for c in codes][:5],
        "client": client_meta or {},
        "stored": False,
    }
    report = add_report(conn, "camera", "ok", detail, client)
    return {**detail, "report_id": report["id"]}
