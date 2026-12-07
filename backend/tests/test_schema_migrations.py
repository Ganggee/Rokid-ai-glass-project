"""Pre-merge review TEST-02: every released schema version (v1..v6) migrates to the current one without losing data.

Old databases are rebuilt from the schema files of the commits that introduced each version (git history; CI
checks out with fetch-depth 0). Each test then starts the current app on the migrated file and reads from it.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import models
from backend.app.config import load_settings
from backend.app.db import connect, init_db
from backend.app.main import create_app

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "migration-test-token"
# commit that introduced each schema version (git log -- backend/app/models.py)
VERSIONS = {1: "768faa0", 2: "7ebe2dc", 3: "96b03c0", 4: "fd0ce7b", 5: "5d179f3", 6: "07dff40", 7: "bef6090"}
NOW = "2026-11-01T00:00:00.000+00:00"


def old_models(version: int) -> dict:
    r = subprocess.run(["git", "show", f"{VERSIONS[version]}:backend/app/models.py"], capture_output=True, text=True, encoding="utf-8",
                       cwd=str(ROOT))
    if r.returncode != 0:
        pytest.skip("git history not available (CI needs actions/checkout fetch-depth: 0)")
    ns: dict = {}
    exec(r.stdout, ns)  # noqa: S102 - our own committed schema file
    assert ns["SCHEMA_VERSION"] == version
    return ns


def apply_old(conn, version: int) -> None:
    """What init_db of that version did: CREATE IF NOT EXISTS + its additive columns + its version mark."""
    ns = old_models(version)
    conn.executescript(ns["SCHEMA"])
    for table, cols in ns.get("MIGRATION_COLUMNS", {}).items():
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    conn.execute("INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(version),))


def tables(conn) -> dict[str, set[str]]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {n: {r[1] for r in conn.execute(f"PRAGMA table_info({n})")} for n in names}


def put_data(conn, version: int) -> None:
    """One row in the main table of every task that existed at that version."""
    conn.execute("INSERT INTO products(product_id, product_name, stock_qty, unit, created_at, updated_at) "
                 "VALUES ('OLD-1', '이전 제품', 7, 'ea', ?, ?)", (NOW, NOW))
    conn.execute("INSERT INTO inventory_transactions(product_id, tx_type, quantity_delta, stock_before, stock_after, "
                 "source, created_at) VALUES ('OLD-1', 'seed', 7, 0, 7, 'old', ?)", (NOW,))
    if version >= 5:
        conn.execute("INSERT INTO worklogs(id, status, version, author_id, work_date, work_date_source, timezone, "
                     "raw_transcript, structured_json, is_demo, created_at, updated_at) VALUES "
                     "('wl-old', 'confirmed', 1, 'u1', '2026-10-31', 'user', 'Asia/Seoul', '센서 2개 부족', "
                     "'{\"observations\": [\"센서 2개 부족\"]}', 1, ?, ?)", (NOW, NOW))
    if version >= 6:
        conn.execute("INSERT INTO manual_documents(id, product_id, model, manual_title, manual_version, source_kind, "
                     "source_filename, sha256, approval_status, is_demo, active, status, created_at) VALUES "
                     "('md-old', 'DEMO-X100', 'X100', 'DEMO 문서', '1.0', 'text', 'a.txt', 'abc', 'demo', 1, 1, "
                     "'indexed', ?)", (NOW,))


def check_migrated(conn, version: int, tmp_path: Path) -> None:
    assert conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == str(models.SCHEMA_VERSION)
    assert conn.execute("SELECT stock_qty FROM products WHERE product_id='OLD-1'").fetchone()[0] == 7
    assert conn.execute("SELECT SUM(quantity_delta) FROM inventory_transactions WHERE product_id='OLD-1'").fetchone()[0] == 7
    if version >= 5:
        assert conn.execute("SELECT raw_transcript FROM worklogs WHERE id='wl-old'").fetchone()[0] == "센서 2개 부족"
    if version >= 6:
        row = conn.execute("SELECT model, layout_flags FROM manual_documents WHERE id='md-old'").fetchone()
        assert row["model"] == "X100" and row["layout_flags"] is None          # new column, old row untouched
    fresh = connect(tmp_path / "fresh.sqlite3")
    init_db(fresh)
    want = tables(fresh)
    fresh.close()
    got = tables(conn)
    for t, cols in want.items():
        assert t in got, f"v{version}: table {t} missing after migration"
        assert cols <= got[t], f"v{version}: {t} missing columns {sorted(cols - got[t])}"


@pytest.mark.parametrize("version", sorted(VERSIONS))
def test_each_old_version_migrates_to_current_keeping_data(tmp_path, version):
    db = tmp_path / f"v{version}.sqlite3"
    c = connect(db)
    apply_old(c, version)
    put_data(c, version)
    init_db(c)
    init_db(c)  # a second start changes nothing
    check_migrated(c, version, tmp_path)
    c.close()


def test_sequential_upgrade_v1_to_current_then_app_reads_it(tmp_path):
    db = tmp_path / "chain.sqlite3"
    c = connect(db)
    apply_old(c, 1)
    put_data(c, 1)
    for v in range(2, 7):                    # the path a long-lived PoC database really took
        apply_old(c, v)
        if v == 5:
            put_data_v5 = ("INSERT INTO worklogs(id, status, version, author_id, work_date, work_date_source, timezone, "
                           "raw_transcript, is_demo, created_at, updated_at) VALUES ('wl-old', 'confirmed', 1, 'u1', "
                           "'2026-10-31', 'user', 'Asia/Seoul', '센서 2개 부족', 1, ?, ?)")
            c.execute(put_data_v5, (NOW, NOW))
    init_db(c)
    check_migrated(c, 5, tmp_path)
    c.close()

    s = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=db, upload_dir=tmp_path / "u")
    with TestClient(create_app(s)) as api:
        api.headers.update({"Authorization": f"Bearer {TOKEN}"})
        assert api.get("/health").status_code == 200
        r = api.get("/api/v1/inventory/products", params={"q": "이전"})
        assert r.status_code == 200 and any(p["product_id"] == "OLD-1" and p["stock_qty"] == 7 for p in r.json()["items"])
        w = api.get("/api/v1/worklogs/wl-old")
        assert w.status_code == 200 and w.json()["raw_transcript"] == "센서 2개 부족"
        assert api.get("/api/v1/guides/manuals").status_code == 200



def _all_schema_commits() -> list[str]:
    r = subprocess.run(["git", "log", "--format=%h", "--", "backend/app/models.py"], capture_output=True, text=True, encoding="utf-8",
                       cwd=str(ROOT))
    return r.stdout.split() if r.returncode == 0 else []


@pytest.mark.parametrize("commit", _all_schema_commits() or ["no-git-history"])
def test_every_historical_schema_file_migrates_and_exports(tmp_path, commit):
    """Independent review: the version-introducing commits are not enough - 0f86e0a changed excel_exports inside
    v2. Every commit that touched models.py is rebuilt, migrated, compared with a fresh DB and used once."""
    if commit == "no-git-history":
        pytest.skip("git history not available")
    from backend.app.services import excel_sync as xs

    r = subprocess.run(["git", "show", f"{commit}:backend/app/models.py"], capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    ns: dict = {}
    exec(r.stdout, ns)  # noqa: S102 - our own committed schema file
    c = connect(tmp_path / "h.sqlite3")
    c.executescript(ns["SCHEMA"])
    for table, cols in ns.get("MIGRATION_COLUMNS", {}).items():
        existing = {x[1] for x in c.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in existing:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    c.execute("INSERT INTO products(product_id, product_name, stock_qty, unit, created_at, updated_at) "
              "VALUES ('OLD-1', '이전 제품', 7, 'ea', ?, ?)", (NOW, NOW))
    init_db(c)
    fresh = connect(tmp_path / "fresh.sqlite3")
    init_db(fresh)
    want, got = tables(fresh), tables(c)
    fresh.close()
    for t, cols in want.items():
        assert t in got and cols <= got[t], f"{commit}: {t} missing {sorted(cols - got.get(t, set()))}"
    if "excel_exports" in got:
        assert xs.sync_once(c, tmp_path / "x" / "inventory.xlsx", apply=True, policy="merge_delta")["status"] == "exported"
    c.close()
