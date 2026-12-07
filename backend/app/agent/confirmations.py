"""Confirmation Manager: the only path from an agent proposal to a data change.

prepare -> (person sees target + change) -> confirm(id) -> server re-validates inside the business function -> result

Guarantees
* a confirmation belongs to ONE session; another session's id is NOT_FOUND
* payload (product, quantity, items ...) is frozen at prepare time; a correction creates a new confirmation and the
  old one becomes 'superseded' (so "아니 하나만" can never execute the earlier "2개")
* TTL (AGENT_CONFIRMATION_TTL_SECONDS); expired -> CONFIRMATION_EXPIRED, nothing written
* pending -> executing is a single guarded UPDATE: two confirms at once cannot both run
* the business call uses idempotency_key = "agent:<confirmation id>", so a retry after a crash/timeout while
  'executing' replays the original transaction instead of applying it twice (inventory_service.use_stock etc.)
* executed -> a repeated confirm returns the stored result with replayed=true
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ..db import utcnow, write_transaction
from ..errors import ApiError

NOT_FOUND = "CONFIRMATION_NOT_FOUND"
EXPIRED = "CONFIRMATION_EXPIRED"
NOT_PENDING = "CONFIRMATION_NOT_PENDING"

# action -> executor(conn, settings, payload, idempotency_key) -> result dict (raises ApiError on business failure)
EXECUTORS: dict[str, Callable[..., dict[str, Any]]] = {}


def executor(action: str):
    def deco(fn):
        EXECUTORS[action] = fn
        return fn
    return deco


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _row_dict(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "action": r["action"], "summary": r["summary"], "status": r["status"],
            "payload": json.loads(r["payload_json"]), "expires_at": r["expires_at"], "created_at": r["created_at"],
            "result": json.loads(r["result_json"]) if r["result_json"] else None, "error_code": r["error_code"]}


def pending(conn: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM agent_confirmations WHERE session_id = ? AND status = 'pending' "
                     "ORDER BY created_at DESC LIMIT 1", (session_id,)).fetchone()
    if r is None:
        return None
    if r["expires_at"] < _now().isoformat(timespec="milliseconds"):
        with write_transaction(conn):
            conn.execute("UPDATE agent_confirmations SET status = 'expired', decided_at = ? WHERE id = ? AND status = 'pending'",
                         (utcnow(), r["id"]))
        return None
    return _row_dict(r)


def create(conn: sqlite3.Connection, session_id: str, action: str, payload: dict[str, Any], summary: str,
           ttl_seconds: int) -> dict[str, Any]:
    if action not in EXECUTORS:
        raise ValueError(f"no executor for {action}")
    cid = uuid.uuid4().hex
    now = _now()
    with write_transaction(conn):
        conn.execute("UPDATE agent_confirmations SET status = 'superseded', decided_at = ? WHERE session_id = ? "
                     "AND status = 'pending'", (utcnow(), session_id))
        conn.execute("INSERT INTO agent_confirmations(id, session_id, action, payload_json, summary, status, idempotency_key, "
                     "created_at, expires_at) VALUES (?,?,?,?,?, 'pending', ?, ?, ?)",
                     (cid, session_id, action, json.dumps(payload, ensure_ascii=False), summary, f"agent:{cid}",
                      now.isoformat(timespec="milliseconds"),
                      (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="milliseconds")))
    return _row_dict(conn.execute("SELECT * FROM agent_confirmations WHERE id = ?", (cid,)).fetchone())


def cancel(conn: sqlite3.Connection, session_id: str, confirmation_id: str | None = None) -> list[str]:
    q = "UPDATE agent_confirmations SET status = 'cancelled', decided_at = ? WHERE session_id = ? AND status = 'pending'"
    args: list[Any] = [utcnow(), session_id]
    if confirmation_id:
        q += " AND id = ?"
        args.append(confirmation_id)
    with write_transaction(conn):
        ids = [r[0] for r in conn.execute("SELECT id FROM agent_confirmations WHERE session_id = ? AND status = 'pending'"
                                          + (" AND id = ?" if confirmation_id else ""),
                                          [session_id] + ([confirmation_id] if confirmation_id else [])).fetchall()]
        conn.execute(q, args)
    return ids


def confirm(conn: sqlite3.Connection, settings, session_id: str, confirmation_id: str) -> dict[str, Any]:
    """-> {"confirmation": {...}, "result": {...}, "replayed": bool}. Raises ApiError with a stable code."""
    r = conn.execute("SELECT * FROM agent_confirmations WHERE id = ? AND session_id = ?",
                     (confirmation_id, session_id)).fetchone()
    if r is None:
        raise ApiError(404, NOT_FOUND, "No such confirmation in this session")
    st = r["status"]
    if st == "executed":
        return {"confirmation": _row_dict(r), "result": json.loads(r["result_json"] or "{}"), "replayed": True}
    if st in ("cancelled", "superseded", "failed"):
        raise ApiError(409, NOT_PENDING, f"This confirmation is {st}; nothing was changed", {"status": st})
    now = _now().isoformat(timespec="milliseconds")
    if st == "expired" or (st == "pending" and r["expires_at"] < now):
        with write_transaction(conn):
            conn.execute("UPDATE agent_confirmations SET status = 'expired', decided_at = ? WHERE id = ? AND status = 'pending'",
                         (utcnow(), confirmation_id))
        raise ApiError(409, EXPIRED, "The confirmation expired; nothing was changed. Ask again.")
    if st == "pending":
        with write_transaction(conn):
            claimed = conn.execute("UPDATE agent_confirmations SET status = 'executing', decided_at = ? "
                                   "WHERE id = ? AND status = 'pending'", (utcnow(), confirmation_id)).rowcount
        if claimed != 1:  # someone else claimed it between the read and the update
            return confirm(conn, settings, session_id, confirmation_id)
    # st == 'executing' (crash / timeout during a previous attempt) falls through: the business call is idempotent
    payload = json.loads(r["payload_json"])
    try:
        result = EXECUTORS[r["action"]](conn, settings, payload, r["idempotency_key"])
    except ApiError as exc:
        with write_transaction(conn):
            conn.execute("UPDATE agent_confirmations SET status = 'failed', error_code = ?, result_json = ? WHERE id = ?",
                         (exc.code, json.dumps(exc.to_body(), ensure_ascii=False), confirmation_id))
        raise
    # any other exception leaves status 'executing': a retry replays with the same idempotency key
    with write_transaction(conn):
        conn.execute("UPDATE agent_confirmations SET status = 'executed', result_json = ? WHERE id = ?",
                     (json.dumps(result, ensure_ascii=False, default=str), confirmation_id))
    row = conn.execute("SELECT * FROM agent_confirmations WHERE id = ?", (confirmation_id,)).fetchone()
    return {"confirmation": _row_dict(row), "result": result, "replayed": bool(result.get("replayed"))}
