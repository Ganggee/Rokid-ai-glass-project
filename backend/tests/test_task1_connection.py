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
