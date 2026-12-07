"""Per-session conversation context, stored in SQLite (no new infrastructure).

A session is identified by the client's session_id (one per glasses page visit / device). It holds:
  history  - last N turns as plain text (user utterance, agent reply). Tool payloads are NOT kept as history;
             the facts the next turn needs live in ``state`` instead.
  state    - domain, last_product, last_candidates, last_guide, meal_draft, meal_session_id, worklog_id,
             pending_action (camera request), last_tool_result (short)
Pending confirmations live in agent_confirmations (see confirmations.py).
Sessions expire after AGENT_SESSION_TTL_MINUTES of inactivity; an expired session is deleted when touched.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .. import errors
from ..db import utcnow, write_transaction
from ..errors import ApiError

SESSION_ID = re.compile(r"^[A-Za-z0-9_.:-]{4,64}$")
MAX_HISTORY_CHARS = 600  # per stored message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.isoformat(timespec="milliseconds")


def check_session_id(session_id: str) -> str:
    if not session_id or not SESSION_ID.match(session_id):
        raise ApiError(422, errors.VALIDATION_ERROR, "session_id must be 4-64 characters: letters, digits, _ . : -")
    return session_id


class Session:
    def __init__(self, session_id: str, state: dict[str, Any], history: list[dict[str, str]], created: bool,
                 expired_previous: bool = False):
        self.session_id = session_id
        self.state = state
        self.history = history
        self.created = created
        self.expired_previous = expired_previous

    def remember(self, role: str, text: str) -> None:
        if text:
            self.history.append({"role": role, "text": text[:MAX_HISTORY_CHARS]})

    def public(self) -> dict[str, Any]:
        st = self.state
        return {"session_id": self.session_id, "domain": st.get("domain"), "last_product": st.get("last_product"),
                "last_candidates": st.get("last_candidates") or [], "pending_action": st.get("pending_action"),
                "meal_draft": st.get("meal_draft"), "meal_session_id": st.get("meal_session_id"),
                "worklog_id": st.get("worklog_id"), "last_guide": {k: v for k, v in (st.get("last_guide") or {}).items()
                                                                  if k != "steps"} or None,
                "history_turns": len(self.history) // 2}


def load(conn: sqlite3.Connection, session_id: str, ttl_minutes: int) -> Session:
    check_session_id(session_id)
    row = conn.execute("SELECT * FROM agent_sessions WHERE session_id = ?", (session_id,)).fetchone()
    if row is not None and row["expires_at"] < _iso(_now()):
        with write_transaction(conn):
            conn.execute("DELETE FROM agent_sessions WHERE session_id = ?", (session_id,))
            conn.execute("UPDATE agent_confirmations SET status = 'expired', decided_at = ? "
                         "WHERE session_id = ? AND status = 'pending'", (utcnow(), session_id))
        return Session(session_id, {}, [], created=True, expired_previous=True)
    if row is None:
        return Session(session_id, {}, [], created=True)
    return Session(session_id, json.loads(row["state_json"] or "{}"), json.loads(row["history_json"] or "[]"), created=False)


def save(conn: sqlite3.Connection, s: Session, ttl_minutes: int, history_turns: int) -> None:
    s.history = s.history[-2 * max(1, history_turns):]
    now = _now()
    with write_transaction(conn):
        conn.execute(
            """INSERT INTO agent_sessions(session_id, created_at, updated_at, expires_at, domain, state_json, history_json)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(session_id) DO UPDATE SET updated_at = excluded.updated_at, expires_at = excluded.expires_at,
               domain = excluded.domain, state_json = excluded.state_json, history_json = excluded.history_json""",
            (s.session_id, _iso(now), _iso(now), _iso(now + timedelta(minutes=ttl_minutes)), s.state.get("domain"),
             json.dumps(s.state, ensure_ascii=False, default=str), json.dumps(s.history, ensure_ascii=False)))


def purge_expired(conn: sqlite3.Connection) -> int:
    now = _iso(_now())
    with write_transaction(conn):
        conn.execute("UPDATE agent_confirmations SET status = 'expired', decided_at = ? WHERE status = 'pending' "
                     "AND expires_at < ?", (now, now))
        return conn.execute("DELETE FROM agent_sessions WHERE expires_at < ?", (now,)).rowcount
