"""Task 1 P0-A: connection-check endpoint used by the glasses' connection badge."""
from __future__ import annotations

import uuid

from backend.app.config import load_settings
from backend.app.main import create_app

from .conftest import AUTH, TOKEN, seed


def test_connection_check_requires_token_and_never_writes(client):
    r = client.get("/api/v1/inventory/connection-check", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHORIZED"
    before = client.get("/api/v1/inventory/transactions").json()["count"]
    body = client.get("/api/v1/inventory/connection-check").json()
    assert body["ok"] is True and body["products"] == 3 and body["server_time"]
    assert body["excel_sync"]["enabled"] is False and body["excel_sync"]["state"] == "disabled"
    assert "INVENTORY_XLSX_PATH" in body["excel_sync"]["reason_text"]
    assert client.get("/api/v1/inventory/transactions").json()["count"] == before


def test_health_is_public_but_connection_check_is_not(client):
    assert client.get("/health", headers={"Authorization": ""}).status_code == 200
    assert client.get("/api/v1/inventory/connection-check", headers={"Authorization": ""}).status_code == 401


def test_connection_check_reports_excel_export_progress(tmp_path):
    from fastapi.testclient import TestClient

    db = tmp_path / "c.sqlite3"
    seed(db)
    xlsx = tmp_path / "linked" / "inventory.xlsx"
    settings = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=db,
                             upload_dir=tmp_path / "uploads", inventory_xlsx_path=xlsx,
                             inventory_xlsx_poll_seconds=0.2)
    app = create_app(settings)
    with TestClient(app) as c:
        c.headers.update(AUTH)
        r = c.post("/api/v1/inventory/use", json={"product_id": "CARE-SENS-AIR-SENSOR", "idempotency_key": uuid.uuid4().hex,
                                                  "confirmed": True})
        assert r.status_code == 200
        import time

        deadline = time.time() + 10
        excel = {}
        while time.time() < deadline:
            excel = c.get("/api/v1/inventory/connection-check").json()["excel_sync"]
            if excel["enabled"] and not excel["pending_export"] and excel["state"] == "ok":
                break
            time.sleep(0.2)
        assert excel["enabled"] is True and excel["state"] == "ok" and excel["pending_export"] is False
        assert excel["exported_seq"] >= excel["change_seq"]
        assert xlsx.exists()


# ---------------------------------------------------------------- P0-B device evidence log
def _qr_png(text: str) -> bytes:
    import cv2

    q = cv2.QRCodeEncoder.create().encode(text)
    q = cv2.resize(q, (q.shape[1] * 10, q.shape[0] * 10), interpolation=cv2.INTER_NEAREST)
    q = cv2.copyMakeBorder(q, 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=255)
    ok, buf = cv2.imencode(".png", cv2.cvtColor(q, cv2.COLOR_GRAY2BGR))
    return buf.tobytes()


def test_device_reports_validate_truncate_and_list(client):
    r = client.post("/api/v1/inventory/device-reports",
                    json={"kind": "speech", "outcome": "ok", "client": "pytest", "detail": {"transcript": "가" * 300}})
    assert r.status_code == 201
    items = client.get("/api/v1/inventory/device-reports", params={"kind": "speech"}).json()["items"]
    assert len(items[0]["detail"]["transcript"]) == 100 and items[0]["detail"]["transcript_truncated"] is True
    assert client.post("/api/v1/inventory/device-reports", json={"kind": "bogus", "outcome": "ok"}).status_code == 422
    big = client.post("/api/v1/inventory/device-reports", json={"kind": "note", "outcome": "ok", "detail": {"x": "a" * 5000}})
    assert big.status_code == 413
    assert client.get("/api/v1/inventory/device-reports", headers={"Authorization": "Bearer nope"}).status_code == 401
    # evidence logging never changes stock
    assert client.get("/api/v1/inventory/products/CARE-SENS-AIR-SENSOR").json()["stock_qty"] == 20


def test_photo_diagnostics_reports_format_without_storing(client, settings):
    before = sorted(p.name for p in settings.upload_dir.rglob("*")) if settings.upload_dir.exists() else []
    r = client.post("/api/v1/inventory/diagnostics/photo", files={"file": ("d.png", _qr_png("HICARDI-PATCH"), "image/png")},
                    headers={"X-Client": "pytest", "X-Client-Mime": "image/png", "X-Client-Bytes": "123"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["server_mime_type"] == "image/png" and body["width"] > 100 and body["stored"] is False
    assert body["decoded_codes"] == ["HICARDI-PATCH"]
    rep = client.get("/api/v1/inventory/device-reports", params={"kind": "camera"}).json()["items"][0]
    assert rep["id"] == body["report_id"] and rep["detail"]["client"]["mime_type"] == "image/png"
    after = sorted(p.name for p in settings.upload_dir.rglob("*")) if settings.upload_dir.exists() else []
    assert before == after  # nothing written to uploads/


def test_v2_database_is_migrated_additively(tmp_path):
    """An iteration-2 (schema v2) DB keeps its rows and gains device_reports + products.low_stock_threshold."""
    import subprocess

    from backend.app.db import connect, init_db
    from backend.app import models

    old_models = subprocess.run(["git", "show", "8018690:backend/app/models.py"], capture_output=True, text=True, encoding="utf-8",
                                cwd=str(__import__("pathlib").Path(__file__).resolve().parents[2]))
    if old_models.returncode != 0:
        import pytest

        pytest.skip("git history not available")
    ns: dict = {}
    exec(old_models.stdout, ns)
    db = tmp_path / "v2.sqlite3"
    c = connect(db)
    c.executescript(ns["SCHEMA"])
    for table, cols in ns["MIGRATION_COLUMNS"].items():
        existing = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in existing:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    c.execute("INSERT INTO products(product_id, product_name, stock_qty, unit, created_at, updated_at) "
              "VALUES ('OLD-1', 'Old item', 7, 'ea', 'x', 'x')")
    assert "low_stock_threshold" not in {r[1] for r in c.execute("PRAGMA table_info(products)")}
    init_db(c)
    init_db(c)  # idempotent
    assert c.execute("SELECT stock_qty FROM products WHERE product_id='OLD-1'").fetchone()[0] == 7
    assert "low_stock_threshold" in {r[1] for r in c.execute("PRAGMA table_info(products)")}
    assert c.execute("SELECT COUNT(*) FROM device_reports").fetchone()[0] == 0
    assert c.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == str(models.SCHEMA_VERSION)
    c.close()


def test_earliest_v1_database_gets_meal_detected_regions(tmp_path):
    """MIG-01: meal_images.detected_regions was added after 768faa0 without a migration -> 500 on photo upload."""
    import subprocess

    from backend.app.db import connect, init_db

    old = subprocess.run(["git", "show", "768faa0:backend/app/models.py"], capture_output=True, text=True, encoding="utf-8",
                         cwd=str(__import__("pathlib").Path(__file__).resolve().parents[2]))
    if old.returncode != 0:
        import pytest

        pytest.skip("git history not available")
    ns: dict = {}
    exec(old.stdout, ns)
    c = connect(tmp_path / "m0.sqlite3")
    c.executescript(ns["SCHEMA"])
    assert "detected_regions" not in {r[1] for r in c.execute("PRAGMA table_info(meal_images)")}
    init_db(c)
    assert "detected_regions" in {r[1] for r in c.execute("PRAGMA table_info(meal_images)")}
    c.close()


def test_first_v2_excel_exports_layout_is_rebuilt_and_export_works(tmp_path):
    """Independent review: a DB from 7037086 (snapshot_json inline) failed every Excel export after migration."""
    import json
    import subprocess

    import pytest

    from backend.app.db import connect, init_db
    from backend.app.services import excel_sync as xs

    old = subprocess.run(["git", "show", "7037086:backend/app/models.py"], capture_output=True, text=True, encoding="utf-8",
                         cwd=str(__import__("pathlib").Path(__file__).resolve().parents[2]))
    if old.returncode != 0:
        pytest.skip("git history not available")
    ns: dict = {}
    exec(old.stdout, ns)
    c = connect(tmp_path / "v2a.sqlite3")
    c.executescript(ns["SCHEMA"])
    c.execute("INSERT INTO products(product_id, product_name, stock_qty, unit, created_at, updated_at) "
              "VALUES ('OLD-1', 'Old item', 7, 'ea', 'x', 'x')")
    snap = json.dumps({"OLD-1": {"stock_qty": 7}}, sort_keys=True)
    c.execute("INSERT INTO excel_exports(export_id, path, change_seq, snapshot_json, sha256, status, created_at) "
              "VALUES ('exp-old', 'inventory.xlsx', 1, ?, 'abc', 'written', 'x'), "
              "('exp-failed', 'inventory.xlsx', 1, '{}', NULL, 'failed', 'x')", (snap,))
    init_db(c)
    init_db(c)  # idempotent
    kept = c.execute("SELECT s.snapshot_json FROM excel_exports e JOIN excel_snapshots s ON s.sha = e.snapshot_sha "
                     "WHERE e.export_id = 'exp-old'").fetchone()
    assert kept and kept[0] == snap                                         # old baseline still usable for merging
    assert c.execute("SELECT COUNT(*) FROM excel_exports_v2_legacy").fetchone()[0] == 2   # nothing deleted
    r = xs.sync_once(c, tmp_path / "linked" / "inventory.xlsx", apply=True, policy="merge_delta")
    assert r["status"] == "exported", r
    c.close()
