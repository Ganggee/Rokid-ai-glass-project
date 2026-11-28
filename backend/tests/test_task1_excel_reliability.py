"""Task 1 P1-B: Excel reliability — content the export does NOT preserve is detected, backed up and disclosed;
lock / conflict / merge / formula / delay states are exposed as indicators. The merge logic itself is unchanged
(the existing tests in test_excel_sync.py still guard it)."""
from __future__ import annotations

import uuid

import pytest
from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill

from backend.app.db import connect
from backend.app.services import excel_sync as xs
from backend.app.services import inventory_service as inv

from .conftest import AUTH, TOKEN, seed

S = "CARE-SENS-AIR-SENSOR"


@pytest.fixture()
def env(tmp_path):
    db = tmp_path / "x.sqlite3"
    seed(db)
    conn = connect(db)
    path = tmp_path / "linked" / "inventory.xlsx"
    yield conn, path, tmp_path / "excel_backups"
    conn.close()


def use(conn, q=1):
    return inv.use_stock(conn, product_id=S, quantity=q, idempotency_key=uuid.uuid4().hex, confirmed=True)


def decorate(path, stock_to=None):
    """What a person typically does in Excel: bold header, fill, wider column, a memo column, a comment,
    a merged cell and an extra sheet with a formula."""
    wb = load_workbook(path)
    ws = wb["inventory"]
    ws["A1"].font = Font(bold=True)
    ws["B2"].fill = PatternFill("solid", fgColor="FFFF00")
    ws.column_dimensions["B"].width = 40
    memo_col = ws.max_column + 1
    ws.cell(1, memo_col, "memo")
    ws.cell(2, memo_col, "창고 A 선반")
    ws["C2"].comment = Comment("확인 필요", "tester")
    ws.merge_cells(start_row=1, start_column=memo_col + 1, end_row=1, end_column=memo_col + 2)
    if stock_to is not None:
        hdr = [c.value for c in ws[1]]
        for r in range(2, ws.max_row + 1):
            if ws.cell(r, hdr.index("product_id") + 1).value == S:
                ws.cell(r, hdr.index("stock_qty") + 1).value = stock_to
    extra = wb.create_sheet("메모")
    extra["A1"] = "=1+1"
    wb.save(path)


def stock_in_file(path):
    ws = load_workbook(path, data_only=True)["inventory"]
    hdr = [c.value for c in ws[1]]
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[hdr.index("product_id")] == S:
            return r[hdr.index("stock_qty")]


def test_inspect_lists_everything_the_export_drops(env):
    conn, path, _ = env
    xs.sync_once(conn, path, apply=True)
    assert xs.inspect_foreign(path) == []  # our own export is clean (no false positive)
    decorate(path)
    kinds = {f["kind"] for f in xs.inspect_foreign(path)}
    assert {"extra_sheet", "extra_column", "formula", "cell_style", "comment", "column_width", "merged_cells"} <= kinds


def test_decorated_file_is_backed_up_and_disclosed_before_replacement(env):
    conn, path, bdir = env
    xs.sync_once(conn, path, apply=True)
    decorate(path, stock_to=25)          # person: +5 in Excel and some decoration
    use(conn)                             # device: -1 meanwhile
    r = xs.sync_once(conn, path, apply=True, auto=True)
    assert r["status"] == "merged_and_exported"
    assert inv.get_product(conn, S)["stock_qty"] == 24 and stock_in_file(path) == 24  # values merged as before
    wb = load_workbook(path)
    assert wb.sheetnames == ["inventory", "transactions", "_sync"]  # the limitation is real ...
    backups = list(bdir.glob("inventory-not-preserved-*.xlsx"))
    assert len(backups) == 1                                        # ... but the original is kept
    kept = load_workbook(backups[0])
    assert "메모" in kept.sheetnames and kept["메모"]["A1"].value == "=1+1" and kept["inventory"]["A1"].font.b
    st = xs.status(conn, path, _Settings())
    assert st["notice"] and st["notice"]["backup"] == str(backups[0])
    assert "추가 시트" in st["notice_text"] and "수식" in st["notice_text"] and backups[0].name in st["notice_text"]
    assert st["indicators"]["content_not_preserved"] is True
    ev = [e for e in st["recent_events"] if e["kind"] == "content_not_preserved"]
    assert len(ev) == 1
    assert xs.acknowledge_notice(conn) == {"acknowledged": True}
    st = xs.status(conn, path, _Settings())
    assert st["notice"] is None and not st["indicators"]["content_not_preserved"] and backups[0].exists()


def test_plain_value_edit_makes_no_backup_and_no_notice(env):
    conn, path, bdir = env
    xs.sync_once(conn, path, apply=True)
    wb = load_workbook(path)
    ws = wb["inventory"]
    ws["E2"] = ws["E2"].value  # touch + save like Excel would, values only
    wb.save(path)
    use(conn)
    assert xs.sync_once(conn, path, apply=True, auto=True)["status"] in ("merged_and_exported", "exported")
    assert not bdir.exists() or not list(bdir.iterdir())
    assert xs.foreign_notice(conn) is None


def test_preview_warns_before_anything_is_dropped(env):
    conn, path, bdir = env
    xs.sync_once(conn, path, apply=True)
    decorate(path, stock_to=21)
    r = xs.sync_once(conn, path, apply=True, dry_run=True)
    assert r["status"] == "preview"
    assert {"extra_sheet", "formula"} <= {f["kind"] for f in r["not_preserved_on_export"]}
    assert not bdir.exists() and xs.foreign_notice(conn) is None
    assert "메모" in load_workbook(path).sheetnames  # preview changed nothing


def test_backups_are_bounded(env, monkeypatch):
    conn, path, bdir = env
    monkeypatch.setattr(xs, "KEEP_FOREIGN_BACKUPS", 2)
    xs.sync_once(conn, path, apply=True)
    for i in range(4):
        decorate(path)
        use(conn)
        assert xs.sync_once(conn, path, apply=True, auto=True)["status"] == "merged_and_exported"
    assert len(list(bdir.glob("inventory-not-preserved-*.xlsx"))) == 2


def test_discard_file_keeps_its_own_backup_only(env):
    conn, path, bdir = env
    xs.sync_once(conn, path, apply=True)
    decorate(path)
    r = xs.resolve(conn, path, "discard_file", confirmed=True, backup_dir=bdir)
    assert r["status"] == "exported" and r["backup"]
    assert len(list(bdir.glob("*-discarded-*"))) == 1 and not list(bdir.glob("*-not-preserved-*"))


def test_indicators_locked_delay_formula(env, monkeypatch):
    conn, path, _ = env
    xs.sync_once(conn, path, apply=True)
    use(conn)

    def locked(a, b):
        raise PermissionError("locked")

    monkeypatch.setattr(xs, "_replace", locked)
    assert xs.sync_once(conn, path, apply=True, auto=True)["status"] == "pending_locked"
    ind = xs.status(conn, path, _Settings())["indicators"]
    assert ind["locked"] and ind["export_pending"] and ind["seconds_since_last_export_while_pending"] is not None
    monkeypatch.undo()
    xs.sync_once(conn, path, apply=True, auto=True)
    wb = load_workbook(path)
    ws = wb["inventory"]
    hdr = [c.value for c in ws[1]]
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, hdr.index("product_id") + 1).value == S:
            ws.cell(r, hdr.index("stock_qty") + 1).value = "=20+1"   # formula without cached value
    wb.save(path)
    assert xs.sync_once(conn, path, apply=True, auto=True)["status"] == "needs_review"
    ind = xs.status(conn, path, _Settings())["indicators"]
    assert ind["formula_rows"] == 1 and ind["invalid_rows"] == 1 and not ind["locked"]


def test_api_status_ack_and_admin_page(tmp_path):
    from fastapi.testclient import TestClient

    from backend.app.config import load_settings
    from backend.app.main import create_app

    settings = load_settings(env_file=tmp_path / "none.env", api_token=TOKEN, database_path=tmp_path / "a.sqlite3",
                             upload_dir=tmp_path / "u", inventory_xlsx_path=tmp_path / "linked" / "inventory.xlsx",
                             inventory_xlsx_poll_seconds=0)
    seed(settings.database_path)
    with TestClient(create_app(settings)) as c:
        c.headers.update(AUTH)
        decorate(settings.inventory_xlsx_path, stock_to=22)
        prev = c.post("/api/v1/inventory/excel-sync", json={}).json()
        assert any(f["kind"] == "extra_sheet" for f in prev["not_preserved_on_export"])
        ok = c.post("/api/v1/inventory/excel-sync", json={"dry_run": False, "confirmed": True}).json()
        assert ok["status"] == "merged_and_exported"
        st = c.get("/api/v1/inventory/excel-sync/status").json()
        assert st["notice"]["backup"].startswith(str(tmp_path / "excel_backups"))
        assert c.get("/api/v1/inventory/connection-check").json()["excel_sync"]["content_not_preserved"] is True
        assert c.post("/api/v1/inventory/excel-sync/acknowledge-notice").json() == {"acknowledged": True}
        assert c.get("/api/v1/inventory/connection-check").json()["excel_sync"]["content_not_preserved"] is False
        html = c.get("/admin/inventory-sync").text
        assert "indicators" in html and "acknowledge-notice" in html and "유지되지 않습니다" in html
        assert c.post("/api/v1/inventory/excel-sync/acknowledge-notice", headers={"Authorization": "Bearer x"}).status_code == 401


class _Settings:
    inventory_xlsx_merge_policy = "merge_delta"
    inventory_xlsx_auto_apply = True
    inventory_xlsx_poll_seconds = 0
