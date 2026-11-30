"""Task 1 P1-C: stock count, low-stock threshold, expiry / LOT lookup, report."""
from __future__ import annotations

import threading
import uuid
from datetime import date

import pytest

from backend.app.db import connect
from backend.app.services import inventory_ops as ops
from backend.app.services import inventory_service as inv

S, A, H = "CARE-SENS-AIR-SENSOR", "CARE-SENS-AIR-APPLICATOR", "HICARDI-PATCH"


def key():
    return "cnt-" + uuid.uuid4().hex


def count(client, pid=S, counted=18, expected=20, k=None, confirmed=True):
    return client.post("/api/v1/inventory/stock-count", json={
        "product_id": pid, "counted_qty": counted, "expected_stock": expected, "idempotency_key": k or key(),
        "confirmed": confirmed})


def test_count_flow_records_one_adjust(client):
    r = count(client, counted=18, expected=20)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"] == "adjusted" and b["diff"] == -2 and b["product"]["stock_qty"] == 18
    tx = b["transaction"]
    assert tx["tx_type"] == "adjust" and tx["source"] == "stock_count" and (tx["stock_before"], tx["stock_after"]) == (20, 18)
    up = count(client, counted=25, expected=18).json()
    assert up["diff"] == 7 and up["product"]["stock_qty"] == 25
    hist = client.get(f"/api/v1/inventory/transactions?product_id={S}").json()["items"]
    assert [t["source"] for t in hist[:2]] == ["stock_count", "stock_count"]


def test_count_requires_confirmation_and_validates(client):
    r = count(client, confirmed=False)
    assert r.status_code == 400 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert count(client, counted=-1).status_code == 422
    assert count(client, pid="NOPE").status_code == 404
    bad = client.post("/api/v1/inventory/stock-count", json={"product_id": S, "counted_qty": 1, "expected_stock": 20,
                                                             "idempotency_key": key(), "confirmed": True, "x": 1})
    assert bad.status_code == 422
    assert client.get(f"/api/v1/inventory/products/{S}").json()["stock_qty"] == 20


def test_no_difference_writes_nothing(client):
    b = count(client, counted=20, expected=20).json()
    assert b["status"] == "no_change" and b["transaction"] is None
    assert all(t["source"] != "stock_count" for t in client.get("/api/v1/inventory/transactions").json()["items"])


def test_count_is_idempotent_and_key_cannot_be_reused(client):
    k = key()
    first = count(client, counted=17, expected=20, k=k).json()
    again = count(client, counted=17, expected=20, k=k).json()   # lost response -> resend
    assert again["replayed"] is True and again["transaction"]["id"] == first["transaction"]["id"]
    assert again["product"]["stock_qty"] == 17
    other = count(client, counted=16, expected=17, k=k)
    assert other.status_code == 409 and other.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    use_key = client.post("/api/v1/inventory/use", json={"product_id": S, "quantity": 1, "idempotency_key": k,
                                                         "confirmed": True})
    assert use_key.status_code == 409
    n = [t for t in client.get("/api/v1/inventory/transactions").json()["items"] if t["source"] == "stock_count"]
    assert len(n) == 1


def test_use_during_count_is_never_overwritten(client):
    """Wearer sees 20 and counts 18; meanwhile someone uses 1 -> 19. The count must not silently set 18."""
    client.post("/api/v1/inventory/use", json={"product_id": S, "quantity": 1, "idempotency_key": key(), "confirmed": True})
    r = count(client, counted=18, expected=20)
    assert r.status_code == 409
    e = r.json()["error"]
    assert e["code"] == "STOCK_CHANGED_SINCE_VIEW" and e["details"]["stock_qty"] == 19
    assert client.get(f"/api/v1/inventory/products/{S}").json()["stock_qty"] == 19
    ok = count(client, counted=18, expected=19).json()   # HUD re-asks with the new difference
    assert ok["diff"] == -1 and ok["product"]["stock_qty"] == 18


def test_concurrent_counts_same_key_apply_once(settings, conn):
    k = key()
    out, errs = [], []

    def run():
        c = connect(settings.database_path)
        try:
            out.append(ops.stock_count(c, product_id=S, counted_qty=12, expected_stock=20, idempotency_key=k, confirmed=True))
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)
        finally:
            c.close()

    ts = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and len(out) == 6 and sum(1 for r in out if not r["replayed"]) == 1
    assert inv.get_product(conn, S)["stock_qty"] == 12


def test_threshold_and_alerts(client):
    assert client.get("/api/v1/inventory/alerts").json()["low_stock"] == []   # off by default
    p = client.put(f"/api/v1/inventory/products/{H}/low-stock-threshold", json={"low_stock_threshold": 15})
    assert p.status_code == 200 and p.json()["low_stock_threshold"] == 15
    assert client.get(f"/api/v1/inventory/products/{H}").json()["low_stock_threshold"] == 15
    low = client.get("/api/v1/inventory/alerts").json()["low_stock"]
    assert [x["product_id"] for x in low] == [H]
    st = client.get(f"/api/v1/inventory/products/{H}/status").json()
    assert st["low_stock"] is True and st["lot_model"] == "single_lot_per_product"
    assert client.put(f"/api/v1/inventory/products/{H}/low-stock-threshold", json={"low_stock_threshold": -1}).status_code == 422
    assert client.put("/api/v1/inventory/products/NOPE/low-stock-threshold", json={"low_stock_threshold": 1}).status_code == 404
    client.put(f"/api/v1/inventory/products/{H}/low-stock-threshold", json={"low_stock_threshold": None})
    assert client.get("/api/v1/inventory/alerts").json()["low_stock"] == []
    assert client.get(f"/api/v1/inventory/products/{H}").json()["stock_qty"] == 15  # never changes stock


def test_expiry_rules(conn):
    today = date(2027, 9, 1)
    assert ops.expiry_info("2027-09-30", 60, today) == {"status": "expiring_soon", "days_left": 29, "expiration_date": "2027-09-30"}
    assert ops.expiry_info("2027-08-31", 60, today)["status"] == "expired"
    assert ops.expiry_info("2028-06-30", 60, today)["status"] == "ok"
    assert ops.expiry_info(None, 60, today)["status"] == "none"
    assert ops.expiry_info("2027/09/30", 60, today)["days_left"] == 29
    assert ops.expiry_info("내년 봄", 60, today)["status"] == "unparsed"
    a = ops.alerts(conn, 60, today)
    assert [x["product_id"] for x in a["expiry"]] == [H]   # 2027-09-30 within 60 days; others later
    a = ops.alerts(conn, 200, today)
    assert [x["product_id"] for x in a["expiry"]] == [H, S]  # sorted by days left


def test_lot_lookup(client):
    r = client.get("/api/v1/inventory/lots/DEMO-LOT-C").json()
    assert [i["product"]["product_id"] for i in r["items"]] == [H] and r["lot_model"] == "single_lot_per_product"
    assert client.get("/api/v1/inventory/lots/NOPE").json()["items"] == []


def test_report_counts_and_user_choices(client):
    count(client, counted=19, expected=20)
    client.post("/api/v1/inventory/use", json={"product_id": A, "quantity": 1, "idempotency_key": key(), "confirmed": True})
    for outcome in ("selected", "selected", "rejected", "manual_fallback"):
        client.post("/api/v1/inventory/recognition-feedback", json={"method": "vision", "outcome": outcome})
    r = client.get("/api/v1/inventory/report").json()
    assert r["stock_counts"] == 1 and r["products"] == 3
    srcs = {(t["tx_type"], t["source"]): t["count"] for t in r["transactions"]}
    assert srcs[("adjust", "stock_count")] == 1 and srcs[("use", "api")] == 1
    assert r["user_choice_by_method"]["vision"] == {"selected": 2, "rejected": 1, "manual_fallback": 1, "selected_share": 0.5}
    assert "NOT a recognition accuracy" in r["note"]
    assert client.get("/api/v1/inventory/report?days=0").status_code == 422


def test_count_triggers_excel_export(tmp_path):
    from fastapi.testclient import TestClient
    from openpyxl import load_workbook

    from backend.app.config import load_settings
    from backend.app.main import create_app

    from .conftest import AUTH, TOKEN, seed

    settings = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "a.sqlite3",
                             upload_dir=tmp_path / "u", inventory_xlsx_path=tmp_path / "linked" / "inventory.xlsx",
                             inventory_xlsx_poll_seconds=0)
    seed(settings.database_path)
    with TestClient(create_app(settings)) as c:
        c.headers.update(AUTH)
        assert count(c, counted=11, expected=20).json()["status"] == "adjusted"
        c.post("/api/v1/inventory/excel-sync", json={"dry_run": False, "confirmed": True})
        ws = load_workbook(settings.inventory_xlsx_path, data_only=True)["inventory"]
        hdr = [x.value for x in ws[1]]
        vals = {r[hdr.index("product_id")]: r[hdr.index("stock_qty")] for r in ws.iter_rows(min_row=2, values_only=True)}
        assert vals[S] == 11 and "low_stock_threshold" not in hdr


@pytest.mark.parametrize("field", ["counted_qty", "expected_stock"])
def test_count_missing_fields(client, field):
    body = {"product_id": S, "counted_qty": 1, "expected_stock": 20, "idempotency_key": key(), "confirmed": True}
    body.pop(field)
    assert client.post("/api/v1/inventory/stock-count", json=body).status_code == 422
