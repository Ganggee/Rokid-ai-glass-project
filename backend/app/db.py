"""SQLite connection helpers.

* WAL journal + busy timeout so the API and CLI scripts can share the file.
* Connections run in autocommit mode (isolation_level=None); writers open an
  explicit ``BEGIN IMMEDIATE`` transaction via :func:`write_transaction`, which
  takes the database write lock up front so read-check-write sequences (stock
  check then decrement) are atomic.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .models import MIGRATION_COLUMNS, SCHEMA, SCHEMA_VERSION


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    return conn


def _rebuild_old_excel_exports(conn: sqlite3.Connection) -> list[str]:
    """Pre-merge review (independent reviewer): the first v2 layout (7037086) kept the merge baseline inline
    (excel_exports.snapshot_json NOT NULL, status written|failed). 0f86e0a moved it to excel_snapshots without a
    version bump, so such a database failed every export ('no column named snapshot_sha'). An ADD COLUMN is not
    enough (the old NOT NULL column would block inserts): the table is rebuilt. Written baselines are kept so
    files carrying their export_id still merge; the old table is kept as excel_exports_v2_legacy (nothing deleted)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(excel_exports)")}
    if not cols or "snapshot_sha" in cols:
        return []
    import hashlib

    conn.execute("ALTER TABLE excel_exports RENAME TO excel_exports_v2_legacy")
    conn.executescript(SCHEMA)  # creates the current excel_exports / excel_snapshots
    rows = conn.execute("SELECT export_id, path, change_seq, snapshot_json, sha256, created_at FROM excel_exports_v2_legacy "
                        "WHERE status = 'written' AND snapshot_json IS NOT NULL").fetchall()
    for r in rows:
        snap_sha = hashlib.sha256(r[3].encode("utf-8")).hexdigest()
        conn.execute("INSERT OR IGNORE INTO excel_snapshots(sha, snapshot_json, created_at) VALUES (?,?,?)",
                     (snap_sha, r[3], r[5]))
        conn.execute("INSERT OR IGNORE INTO excel_exports(export_id, path, change_seq, snapshot_sha, sha256, status, "
                     "created_at) VALUES (?,?,?,?,?, 'written', ?)", (r[0], r[1], r[2], snap_sha, r[4], r[5]))
    return [f"excel_exports rebuilt ({len(rows)} baselines kept, old table excel_exports_v2_legacy)"]


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Add columns introduced after v1. Idempotent: checks PRAGMA table_info first."""
    added = _rebuild_old_excel_exports(conn)
    for table, cols in MIGRATION_COLUMNS.items():
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, decl in cols:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                added.append(f"{table}.{name}")
    # v1 non-DEMO rows (e.g. MFDS_API) got the column default 'demo_mock' -> keep them ranked above DEMO (review M-1)
    conn.execute("UPDATE nutrition_references SET verification = 'legacy_api' WHERE is_demo = 0 AND verification = 'demo_mock'")
    return added


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    migrate(conn)
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(SCHEMA_VERSION),),
    )


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT, rolling back on any exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
