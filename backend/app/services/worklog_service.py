"""Field work log (Task 4): draft -> photos / transcript -> structure preview -> confirm -> list / edit / delete.

* A draft is NOT a record. It expires (WORKLOG_DRAFT_TTL_HOURS) and is purged with its photos.
* confirm is the only way to create the record; it is idempotent per key (retry after a lost response = 1 row).
* every change after confirm (patch, photo removal, delete) bumps ``version`` and writes worklog_revisions.
* photos live in UPLOAD_DIR/worklogs/<id>/ (never next to meal photos), re-encoded without EXIF/GPS, served
  only through authenticated endpoints; files are removed after WORKLOG_PHOTO_RETENTION_DAYS (metadata kept).
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import errors
from ..db import utcnow, write_transaction
from ..errors import ApiError
from . import worklog_parser
from .diary_parser import get_tz
from .image_io import IncomingImage

NOT_DRAFT = "WORKLOG_NOT_DRAFT"
ALREADY_CONFIRMED = "WORKLOG_ALREADY_CONFIRMED"
TRANSCRIPT_REQUIRED = "TRANSCRIPT_REQUIRED"
TOO_MANY_PHOTOS = "TOO_MANY_PHOTOS"
VERSION_CONFLICT = "VERSION_CONFLICT"
LIST_FIELDS = ("context", "observations", "actions_completed", "follow_up_actions", "actions_unclear")


def today(settings) -> date:
    return datetime.now(get_tz(settings.app_timezone)).date()


def _row(conn, wid: str, include_deleted: bool = False):
    r = conn.execute("SELECT * FROM worklogs WHERE id = ?", (wid,)).fetchone()
    if r is None or (r["status"] == "deleted" and not include_deleted):
        raise ApiError(404, errors.NOT_FOUND, "Work log not found")
    return r


def _photos(conn, wid: str) -> list[dict[str, Any]]:
    out = []
    for p in conn.execute("SELECT * FROM worklog_photos WHERE worklog_id = ? ORDER BY position", (wid,)).fetchall():
        out.append({"photo_id": p["id"], "position": p["position"], "mime_type": p["mime_type"], "width": p["width"],
                    "height": p["height"], "size_bytes": p["size_bytes"], "sha256": p["sha256"], "source": p["source"],
                    "captured_at": p["captured_at"], "uploaded_at": p["uploaded_at"], "privacy_flag": p["privacy_flag"],
                    "available": p["file_path"] is not None, "purged_at": p["purged_at"],
                    "url": f"/api/v1/worklogs/{wid}/photos/{p['id']}" if p["file_path"] else None})
    return out


def to_dict(conn, r, detail: bool = True) -> dict[str, Any]:
    d = {
        "id": r["id"], "status": r["status"], "version": r["version"], "author_id": r["author_id"],
        "work_date": r["work_date"], "work_date_source": r["work_date_source"], "timezone": r["timezone"],
        "location_text": r["location_text"], "assignee_text": r["assignee_text"], "products_text": r["products_text"],
        "work_type": r["work_type"], "products": json.loads(r["products_json"] or "[]"),
        "structure_source": r["structure_source"], "is_demo": bool(r["is_demo"]),
        "created_at": r["created_at"], "updated_at": r["updated_at"], "confirmed_at": r["confirmed_at"],
        "deleted_at": r["deleted_at"], "draft_expires_at": r["draft_expires_at"],
        "photo_count": conn.execute("SELECT COUNT(*) FROM worklog_photos WHERE worklog_id = ?", (r["id"],)).fetchone()[0],
    }
    structured = json.loads(r["structured_json"]) if r["structured_json"] else None
    d["summary"] = structured["summary"] if structured else None
    d["record_status"] = structured["status"] if structured else None
    if detail:
        d.update(raw_transcript=r["raw_transcript"], edited_transcript=r["edited_transcript"],
                 transcription_method=r["transcription_method"], structured=structured,
                 preview=json.loads(r["preview_json"]) if r["preview_json"] else None, photos=_photos(conn, r["id"]),
                 revisions=conn.execute("SELECT COUNT(*) FROM worklog_revisions WHERE worklog_id = ?",
                                        (r["id"],)).fetchone()[0])
    return d


# ------------------------------------------------------------------ draft
def create_draft(conn: sqlite3.Connection, settings, *, client_draft_id: str | None = None, work_date: str | None = None,
                 location_text: str | None = None, assignee_text: str | None = None,
                 products_text: str | None = None) -> dict[str, Any]:
    with write_transaction(conn):
        if client_draft_id:
            ex = conn.execute("SELECT * FROM worklogs WHERE client_draft_id = ?", (client_draft_id,)).fetchone()
            if ex is not None:
                return {**to_dict(conn, ex), "replayed": True}
        now = utcnow()
        wid = uuid.uuid4().hex
        expires = (datetime.now(timezone.utc) + timedelta(hours=settings.worklog_draft_ttl_hours)).isoformat(timespec="seconds")
        conn.execute(
            """INSERT INTO worklogs(id, status, version, client_draft_id, author_id, work_date, work_date_source, timezone,
               location_text, assignee_text, products_text, is_demo, created_at, updated_at, draft_expires_at)
               VALUES (?, 'draft', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (wid, client_draft_id, settings.worklog_author_id, work_date or today(settings).isoformat(),
             "user" if work_date else "server_default", settings.app_timezone, location_text, assignee_text,
             products_text, 1 if settings.worklog_is_demo else 0, now, now, expires))
        return {**to_dict(conn, _row(conn, wid)), "replayed": False}


def _draft(conn, wid: str):
    r = _row(conn, wid)
    if r["status"] != "draft":
        raise ApiError(409, NOT_DRAFT, "This work log is already confirmed; use PATCH to change it")
    return r


def update_draft(conn, wid: str, fields: dict[str, Any]) -> dict[str, Any]:
    with write_transaction(conn):
        _draft(conn, wid)
        sets, vals = [], []
        for k in ("location_text", "assignee_text", "products_text"):
            if k in fields:
                sets.append(f"{k} = ?")
                vals.append((fields[k] or "").strip() or None)
        if fields.get("work_date"):
            sets += ["work_date = ?", "work_date_source = 'user'"]
            vals.append(fields["work_date"])
        if sets:
            conn.execute(f"UPDATE worklogs SET {', '.join(sets)}, updated_at = ? WHERE id = ?", (*vals, utcnow(), wid))
        return to_dict(conn, _row(conn, wid))


def set_transcript(conn, wid: str, *, raw: str, edited: str | None, method: str) -> dict[str, Any]:
    raw_c = (raw or "").strip()
    edited_c = (edited or "").strip() or None
    if not raw_c and not edited_c:
        raise ApiError(422, TRANSCRIPT_REQUIRED, "Transcript text is empty")
    with write_transaction(conn):
        _draft(conn, wid)
        conn.execute("UPDATE worklogs SET raw_transcript = ?, edited_transcript = ?, transcription_method = ?, "
                     "preview_json = NULL, updated_at = ? WHERE id = ?", (raw_c or edited_c, edited_c, method, utcnow(), wid))
        return to_dict(conn, _row(conn, wid))


# ------------------------------------------------------------------ photos
def _dir(settings, wid: str) -> Path:
    return settings.upload_dir / "worklogs" / wid


def add_photo(conn, settings, wid: str, image: IncomingImage, *, captured_at: str | None, source: str) -> dict[str, Any]:
    if image.width * image.height == 0:
        raise ApiError(415, errors.UNSUPPORTED_MEDIA_TYPE, "Empty image")
    clean = image.to_clean_jpeg(quality=88)  # EXIF/GPS dropped, orientation applied
    folder = _dir(settings, wid)
    with write_transaction(conn):
        _draft(conn, wid)
        dup = conn.execute("SELECT id FROM worklog_photos WHERE worklog_id = ? AND raw_sha256 = ?",
                           (wid, image.sha256)).fetchone()
        if dup is not None:
            p = next(x for x in _photos(conn, wid) if x["photo_id"] == dup["id"])
            return {**p, "duplicate": True}
        n = conn.execute("SELECT COUNT(*) FROM worklog_photos WHERE worklog_id = ?", (wid,)).fetchone()[0]
        if n >= settings.worklog_max_photos:
            raise ApiError(409, TOO_MANY_PHOTOS, f"At most {settings.worklog_max_photos} photos per work log")
        pid = uuid.uuid4().hex
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{pid}.jpg"
        tmp = folder / f".{pid}.tmp"
        tmp.write_bytes(clean)
        from PIL import Image
        import io

        with Image.open(io.BytesIO(clean)) as im:
            w, h = im.size
        conn.execute(
            """INSERT INTO worklog_photos(id, worklog_id, position, file_path, mime_type, width, height, size_bytes,
               raw_sha256, sha256, source, captured_at, uploaded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (pid, wid, n, str(path.relative_to(settings.upload_dir)), "image/jpeg", w, h, len(clean), image.sha256,
             hashlib.sha256(clean).hexdigest(), source, captured_at, utcnow()))
        conn.execute("UPDATE worklogs SET updated_at = ? WHERE id = ?", (utcnow(), wid))
        tmp.replace(path)
        p = next(x for x in _photos(conn, wid) if x["photo_id"] == pid)
    return {**p, "duplicate": False, "metadata_removed": True}


def photo_file(conn, settings, wid: str, pid: str) -> Path:
    _row(conn, wid)
    p = conn.execute("SELECT file_path FROM worklog_photos WHERE id = ? AND worklog_id = ?", (pid, wid)).fetchone()
    if p is None or p["file_path"] is None:
        raise ApiError(404, errors.NOT_FOUND, "Photo not found (or removed by the retention policy)")
    return settings.upload_dir / p["file_path"]


def remove_photo(conn, settings, wid: str, pid: str, *, confirmed: bool, reason: str | None) -> dict[str, Any]:
    """Draft: just removed. Confirmed record: needs confirmed=true, recorded as a revision (e.g. a face was visible)."""
    with write_transaction(conn):
        r = _row(conn, wid)
        p = conn.execute("SELECT * FROM worklog_photos WHERE id = ? AND worklog_id = ?", (pid, wid)).fetchone()
        if p is None:
            raise ApiError(404, errors.NOT_FOUND, "Photo not found")
        if r["status"] == "confirmed":
            if not confirmed:
                raise ApiError(400, errors.CONFIRMATION_REQUIRED, "confirmed must be true to remove a photo from a saved log")
            _revise(conn, r, "photo_removed", {"photo_id": pid, "sha256": p["sha256"]}, None, reason)
        conn.execute("DELETE FROM worklog_photos WHERE id = ?", (pid,))
        if r["structured_json"]:
            s = json.loads(r["structured_json"])
            s["photo_ids"] = [x for x in s.get("photo_ids", []) if x != pid]
            conn.execute("UPDATE worklogs SET structured_json = ? WHERE id = ?", (json.dumps(s, ensure_ascii=False), wid))
    if p["file_path"]:
        try:
            (settings.upload_dir / p["file_path"]).unlink()
        except OSError:
            pass
    return {"removed": True, "photo_id": pid}


# ------------------------------------------------------------------ structure (preview only)
def transcript_of(r) -> str:
    return (r["edited_transcript"] or r["raw_transcript"] or "").strip()


def structure_preview(conn, settings, wid: str, *, mode: str = "rules", llm_text: str | None = None,
                      analyze_photos: bool = False) -> dict[str, Any]:
    r = _draft(conn, wid)
    text = transcript_of(r)
    if not text:
        raise ApiError(422, TRANSCRIPT_REQUIRED, "Add the spoken or typed description first (POST /transcribe-text)")
    photo_ids = [p["photo_id"] for p in _photos(conn, wid)]
    base = worklog_parser.structure(text, today=today(settings), conn=conn, location=r["location_text"],
                                    assignee=r["assignee_text"], products_text=r["products_text"], work_date=r["work_date"],
                                    work_date_source=r["work_date_source"], photo_ids=photo_ids,
                                    is_demo=bool(r["is_demo"]), mark_done=settings.worklog_rules_mark_done)
    preview = base
    if mode in ("llm", "auto", "device_llm", "agent_llm"):
        from . import worklog_llm

        preview = worklog_llm.refine(conn, settings, base, text, mode=mode, llm_text=llm_text,
                                     user_fields={"location": r["location_text"], "assignee": r["assignee_text"],
                                                  "products": r["products_text"]})
    # WORKLOG-01: photos are only "attached" unless the person asked for photo AI and a provider is set
    from . import worklog_vision

    rows = conn.execute("SELECT id, position, file_path, privacy_flag FROM worklog_photos WHERE worklog_id = ? "
                        "ORDER BY position", (wid,)).fetchall()
    if analyze_photos:
        pa = worklog_vision.analyze(settings, [dict(x) for x in rows], settings.upload_dir)
        preview["visual_observation_candidates"] = pa.pop("candidates")
        preview["warnings"] = list(preview["warnings"]) + pa["warnings"] + worklog_vision.mismatch_warnings(
            preview["visual_observation_candidates"], preview["product_candidates"])
        if pa["is_demo"]:
            preview["is_demo"] = True
    else:
        pa = {"status": "not_requested", "provider": worklog_vision.status(settings)["provider"],
              "analyzed_photo_ids": [], "warnings": []}
    preview["photo_analysis"] = {"status": pa["status"], "provider": pa["provider"], "photos_attached": len(rows),
                                 "photos_analyzed": len(pa["analyzed_photo_ids"]), "is_demo": bool(pa.get("is_demo"))}
    with write_transaction(conn):
        conn.execute("UPDATE worklogs SET preview_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(preview, ensure_ascii=False), utcnow(), wid))
    return {"worklog_id": wid, "preview": preview, "transcript": text, "confirmed": False,
            "note": "Preview only. Nothing is saved as a work log until POST /confirm."}


# ------------------------------------------------------------------ confirm / patch / delete
def _fingerprint(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _revise(conn, r, kind: str, before: Any, after: Any, note: str | None = None) -> int:
    v = int(r["version"]) + 1
    conn.execute("INSERT INTO worklog_revisions(worklog_id, version, kind, changed_at, before_json, after_json, note) "
                 "VALUES (?,?,?,?,?,?,?)", (r["id"], v, kind, utcnow(),
                                             None if before is None else json.dumps(before, ensure_ascii=False),
                                             None if after is None else json.dumps(after, ensure_ascii=False), note))
    conn.execute("UPDATE worklogs SET version = ?, updated_at = ? WHERE id = ?", (v, utcnow(), r["id"]))
    return v


def confirm(conn, settings, wid: str, *, idempotency_key: str, confirmed: bool, structured: dict[str, Any]) -> dict[str, Any]:
    if not confirmed:
        raise ApiError(400, errors.CONFIRMATION_REQUIRED, "confirmed must be true (show the draft and ask first)")
    with write_transaction(conn):
        prev = conn.execute("SELECT * FROM worklogs WHERE confirm_key = ?", (idempotency_key,)).fetchone()
        fp = _fingerprint({"id": wid, "structured": structured})
        if prev is not None:
            if prev["id"] != wid or prev["confirm_fingerprint"] != fp:
                raise ApiError(409, errors.IDEMPOTENCY_KEY_REUSED, "idempotency_key already used for a different confirmation")
            return {**to_dict(conn, prev), "replayed": True}
        r = _row(conn, wid)
        if r["status"] != "draft":
            raise ApiError(409, ALREADY_CONFIRMED, "Already confirmed (with another key); use PATCH to change it")
        if not transcript_of(r):
            raise ApiError(422, TRANSCRIPT_REQUIRED, "A work log needs the spoken or typed description")
        known = {p["photo_id"] for p in _photos(conn, wid)}
        structured = dict(structured)
        structured["photo_ids"] = [p for p in structured.get("photo_ids") or sorted(known) if p in known]
        # photo AI candidates the person did not move into the record are not kept (WORKLOG-01)
        structured["visual_observation_candidates"] = []
        structured = worklog_parser.derive(structured)  # status / summary always match the confirmed lists
        if structured.get("work_date") != r["work_date"]:
            conn.execute("UPDATE worklogs SET work_date = ?, work_date_source = 'user' WHERE id = ?",
                         (structured["work_date"], wid))
        now = utcnow()
        conn.execute(
            """UPDATE worklogs SET status = 'confirmed', structured_json = ?, structure_source = ?, work_type = ?,
               products_json = ?, confirm_key = ?, confirm_fingerprint = ?, confirmed_at = ?, draft_expires_at = NULL,
               updated_at = ? WHERE id = ?""",
            (json.dumps(structured, ensure_ascii=False), structured.get("structure_source") or "user_edited",
             structured.get("work_type"), json.dumps(structured.get("product_candidates") or [], ensure_ascii=False),
             idempotency_key, fp, now, now, wid))
        _revise(conn, r, "confirm", None, structured)
        return {**to_dict(conn, _row(conn, wid)), "replayed": False}


def patch(conn, settings, wid: str, *, base_version: int, confirmed: bool, changes: dict[str, Any],
          edited_transcript: str | None = None, note: str | None = None) -> dict[str, Any]:
    """Edit a confirmed log. Optimistic lock on version; every change is kept in worklog_revisions."""
    if not confirmed:
        raise ApiError(400, errors.CONFIRMATION_REQUIRED, "confirmed must be true")
    if not changes and edited_transcript is None:
        raise ApiError(422, errors.VALIDATION_ERROR, "Nothing to change")
    with write_transaction(conn):
        r = _row(conn, wid)
        if r["status"] != "confirmed":
            raise ApiError(409, NOT_DRAFT, "Only confirmed work logs can be patched (confirm the draft first)")
        if int(r["version"]) != base_version:
            raise ApiError(409, VERSION_CONFLICT, f"Work log changed (now version {r['version']}); reload and retry",
                           {"version": r["version"]})
        before = json.loads(r["structured_json"])
        after = {**before, **changes, "structure_source": "user_edited"}
        conn.execute("UPDATE worklogs SET structured_json = ?, work_type = ?, products_json = ?, "
                     "structure_source = 'user_edited' WHERE id = ?",
                     (json.dumps(after, ensure_ascii=False), after.get("work_type"),
                      json.dumps(after.get("product_candidates") or [], ensure_ascii=False), wid))
        b, a = {k: before.get(k) for k in changes}, {k: after.get(k) for k in changes}
        if "work_date" in changes:
            conn.execute("UPDATE worklogs SET work_date = ?, work_date_source = 'user' WHERE id = ?", (changes["work_date"], wid))
        if edited_transcript is not None:
            if not edited_transcript.strip():
                raise ApiError(422, TRANSCRIPT_REQUIRED, "edited_transcript cannot be empty")
            b["edited_transcript"], a["edited_transcript"] = r["edited_transcript"], edited_transcript.strip()
            conn.execute("UPDATE worklogs SET edited_transcript = ? WHERE id = ?", (edited_transcript.strip(), wid))
        _revise(conn, r, "patch", b, a, note)
        return to_dict(conn, _row(conn, wid))


def delete(conn, settings, wid: str, *, confirmed: bool, hard: bool, reason: str | None) -> dict[str, Any]:
    """Soft delete by default (hidden, photos removed now, row purged after WORKLOG_DELETED_KEEP_DAYS);
    hard=true removes the row, its history and photos immediately. Drafts are always removed completely."""
    if not confirmed:
        raise ApiError(400, errors.CONFIRMATION_REQUIRED, "confirmed must be true to delete a work log")
    with write_transaction(conn):
        r = _row(conn, wid)
        if r["status"] == "draft" or hard:
            conn.execute("DELETE FROM worklogs WHERE id = ?", (wid,))
            mode = "removed"
        else:
            _revise(conn, r, "delete", None, None, reason)
            conn.execute("UPDATE worklog_photos SET file_path = NULL, purged_at = ? WHERE worklog_id = ?", (utcnow(), wid))
            conn.execute("UPDATE worklogs SET status = 'deleted', deleted_at = ? WHERE id = ?", (utcnow(), wid))
            mode = "soft_deleted"
    shutil.rmtree(_dir(settings, wid), ignore_errors=True)
    return {"id": wid, "deleted": mode, "purge_after_days": None if mode == "removed" else settings.worklog_deleted_keep_days}


# ------------------------------------------------------------------ queries
def list_logs(conn, *, date_from: str | None = None, date_to: str | None = None, product: str | None = None,
              work_type: str | None = None, q: str | None = None, status: str = "confirmed", limit: int = 50,
              author_id: str | None = None) -> list[dict]:
    where, vals = ["status = ?"], [status]
    if author_id is not None:
        where.append("author_id = ?")
        vals.append(author_id)
    if date_from:
        where.append("work_date >= ?")
        vals.append(date_from)
    if date_to:
        where.append("work_date <= ?")
        vals.append(date_to)
    if work_type:
        where.append("work_type LIKE ?")
        vals.append(f"%{work_type}%")
    if product:
        where.append("(products_json LIKE ? OR products_text LIKE ? OR structured_json LIKE ?)")
        vals += [f"%{product}%"] * 3
    if q:
        where.append("(structured_json LIKE ? OR edited_transcript LIKE ? OR raw_transcript LIKE ?)")
        vals += [f"%{q}%"] * 3
    rows = conn.execute(f"SELECT * FROM worklogs WHERE {' AND '.join(where)} ORDER BY work_date DESC, "
                        f"COALESCE(confirmed_at, created_at) DESC LIMIT ?", (*vals, limit)).fetchall()
    return [to_dict(conn, r, detail=False) for r in rows]


def get(conn, wid: str) -> dict[str, Any]:
    return to_dict(conn, _row(conn, wid))


def revisions(conn, wid: str) -> list[dict[str, Any]]:
    _row(conn, wid)
    rows = conn.execute("SELECT * FROM worklog_revisions WHERE worklog_id = ? ORDER BY id", (wid,)).fetchall()
    return [{"version": x["version"], "kind": x["kind"], "changed_at": x["changed_at"], "note": x["note"],
             "before": json.loads(x["before_json"]) if x["before_json"] else None,
             "after": json.loads(x["after_json"]) if x["after_json"] else None} for x in rows]


# ------------------------------------------------------------------ retention
def purge(conn, settings, *, dry_run: bool = False, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    iso = now.isoformat(timespec="seconds")
    photo_cut = (now - timedelta(days=settings.worklog_photo_retention_days)).isoformat(timespec="seconds")
    del_cut = (now - timedelta(days=settings.worklog_deleted_keep_days)).isoformat(timespec="seconds")
    drafts = [r["id"] for r in conn.execute("SELECT id FROM worklogs WHERE status = 'draft' AND draft_expires_at < ?",
                                            (iso,)).fetchall()]
    deleted = [r["id"] for r in conn.execute("SELECT id FROM worklogs WHERE status = 'deleted' AND deleted_at < ?",
                                             (del_cut,)).fetchall()]
    old_photos = conn.execute("SELECT id, worklog_id, file_path FROM worklog_photos WHERE file_path IS NOT NULL "
                              "AND uploaded_at < ?", (photo_cut,)).fetchall()
    res = {"expired_drafts": len(drafts), "deleted_logs_purged": len(deleted), "photos_purged": len(old_photos),
           "dry_run": dry_run, "policy": {"draft_ttl_hours": settings.worklog_draft_ttl_hours,
                                          "photo_retention_days": settings.worklog_photo_retention_days,
                                          "deleted_keep_days": settings.worklog_deleted_keep_days}}
    if dry_run:
        return res
    with write_transaction(conn):
        for wid in drafts + deleted:
            conn.execute("DELETE FROM worklogs WHERE id = ?", (wid,))
        for p in old_photos:
            conn.execute("UPDATE worklog_photos SET file_path = NULL, purged_at = ? WHERE id = ?", (iso, p["id"]))
    for wid in drafts + deleted:
        shutil.rmtree(_dir(settings, wid), ignore_errors=True)
    for p in old_photos:
        try:
            (settings.upload_dir / p["file_path"]).unlink()
        except OSError:
            pass
    return res
