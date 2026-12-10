"""Task 1 P1-C: stock count, low-stock threshold, expiry / LOT lookup and the PoC report.

Data model note (see docs/task1-lot-evaluation.md): one product row carries ONE lot_no / expiration_date.
Nothing here claims multi-LOT stock; lot lookup only answers "which product row has this LOT".
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .. import errors
from ..db import utcnow, write_transaction
from ..errors import ApiError
from .inventory_service import _product, _tx, recognition_stats

STOCK_CHANGED = "STOCK_CHANGED_SINCE_VIEW"


# ------------------------------------------------------------------ stock count (실사)
def stock_count(conn: sqlite3.Connection, *, product_id: str, counted_qty: int, expected_stock: int,
                idempotency_key: str, confirmed: bool, note: str | None = None,
                client_timestamp: str | None = None, source: str = "stock_count") -> dict[str, Any]:
    """Set stock to the physically counted quantity, recorded as ONE 'adjust' transaction (source 'stock_count').

    expected_stock = the stock the wearer saw when counting. If it changed meanwhile (someone used one),
    nothing is written and 409 STOCK_CHANGED_SINCE_VIEW returns the new value, so the HUD can show the new
    difference and ask again — a count never silently overwrites a use it did not see.
    Idempotent per key: a resend returns the original result (replayed=true)."""
    if not confirmed:
        raise ApiError(400, errors.CONFIRMATION_REQUIRED, "confirmed must be true (show the difference and ask first)")
    if counted_qty < 0 or expected_stock < 0:
        raise ApiError(422, errors.VALIDATION_ERROR, "counted_qty and expected_stock must be >= 0")
    with write_transaction(conn):
        existing = conn.execute("SELECT * FROM inventory_transactions WHERE idempotency_key = ?",
                                (idempotency_key,)).fetchone()
        if existing is not None:
            if (existing["product_id"] != product_id or existing["source"] != source
                    or existing["stock_after"] != counted_qty):
                raise ApiError(409, errors.IDEMPOTENCY_KEY_REUSED, "This idempotency_key was already used for a different request.",
                               {"existing_transaction_id": existing["id"]})
            p = conn.execute("SELECT * FROM products WHERE product_id = ?", (product_id,)).fetchone()
            return {"status": "adjusted", "diff": existing["quantity_delta"], "product": _product(p),
                    "transaction": _tx(existing), "replayed": True}
        p = conn.execute("SELECT * FROM products WHERE product_id = ?", (product_id,)).fetchone()
        if p is None:
            raise ApiError(404, errors.PRODUCT_NOT_FOUND, f"Product '{product_id}' not found")
        current = p["stock_qty"]
        if current != expected_stock:
            raise ApiError(409, STOCK_CHANGED, f"Stock changed from {expected_stock} to {current} while counting; check again.",
                           {"stock_qty": current, "expected_stock": expected_stock, "counted_qty": counted_qty})
        diff = counted_qty - current
        if diff == 0:
            return {"status": "no_change", "diff": 0, "product": _product(p), "transaction": None, "replayed": False}
        now = utcnow()
        conn.execute("UPDATE products SET stock_qty = ?, updated_at = ? WHERE product_id = ?", (counted_qty, now, product_id))
        tx_id = conn.execute(
            """INSERT INTO inventory_transactions
               (product_id, tx_type, quantity_delta, stock_before, stock_after, idempotency_key, source,
                client_timestamp, note, created_at)
               VALUES (?, 'adjust', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (product_id, diff, current, counted_qty, idempotency_key, source, client_timestamp, note, now)).lastrowid
        tx = conn.execute("SELECT * FROM inventory_transactions WHERE id = ?", (tx_id,)).fetchone()
        p = conn.execute("SELECT * FROM products WHERE product_id = ?", (product_id,)).fetchone()
        return {"status": "adjusted", "diff": diff, "product": _product(p), "transaction": _tx(tx), "replayed": False}


# ------------------------------------------------------------------ low stock
def set_low_stock_threshold(conn: sqlite3.Connection, product_id: str, threshold: int | None) -> dict[str, Any]:
    if threshold is not None and threshold < 0:
        raise ApiError(422, errors.VALIDATION_ERROR, "threshold must be >= 0 or null")
    with write_transaction(conn):
        cur = conn.execute("UPDATE products SET low_stock_threshold = ?, updated_at = ? WHERE product_id = ?",
                           (threshold, utcnow(), product_id))
        if cur.rowcount != 1:
            raise ApiError(404, errors.PRODUCT_NOT_FOUND, f"Product '{product_id}' not found")
        p = conn.execute("SELECT * FROM products WHERE product_id = ?", (product_id,)).fetchone()
    return _product(p)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    s = str(value).strip()
    for cand in (s[:10], s[:10].replace("/", "-").replace(".", "-")):
        try:
            return date.fromisoformat(cand)
        except ValueError:
            continue
    return None


def expiry_info(expiration_date: str | None, warning_days: int, today: date | None = None) -> dict[str, Any]:
    today = today or datetime.now(timezone.utc).date()
    d = _parse_date(expiration_date)
    if expiration_date and d is None:
        return {"status": "unparsed", "days_left": None, "expiration_date": expiration_date}
    if d is None:
        return {"status": "none", "days_left": None, "expiration_date": None}
    left = (d - today).days
    status = "expired" if left < 0 else ("expiring_soon" if left <= warning_days else "ok")
    return {"status": status, "days_left": left, "expiration_date": d.isoformat()}


def alerts(conn: sqlite3.Connection, warning_days: int, today: date | None = None) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM products ORDER BY product_id").fetchall()
    low, exp, unparsed = [], [], []
    for r in rows:
        th = r["low_stock_threshold"]
        if th is not None and r["stock_qty"] <= th:
            low.append({"product_id": r["product_id"], "product_name": r["product_name"], "stock_qty": r["stock_qty"],
                        "unit": r["unit"], "low_stock_threshold": th})
        e = expiry_info(r["expiration_date"], warning_days, today)
        item = {"product_id": r["product_id"], "product_name": r["product_name"], "lot_no": r["lot_no"],
                "stock_qty": r["stock_qty"], **e}
        if e["status"] in ("expired", "expiring_soon"):
            exp.append(item)
        elif e["status"] == "unparsed":
            unparsed.append(item)
    exp.sort(key=lambda x: x["days_left"])
    return {"low_stock": low, "expiry": exp, "expiry_unparsed": unparsed, "warning_days": warning_days,
            "today": (today or datetime.now(timezone.utc).date()).isoformat(),
            "note": "Thresholds are set per product (null = no alert). One LOT/expiry per product row."}


def product_status(conn: sqlite3.Connection, product_id: str, warning_days: int) -> dict[str, Any]:
    p = conn.execute("SELECT * FROM products WHERE product_id = ?", (product_id,)).fetchone()
    if p is None:
        raise ApiError(404, errors.PRODUCT_NOT_FOUND, f"Product '{product_id}' not found")
    th = p["low_stock_threshold"]
    return {"product": _product(p), "low_stock": th is not None and p["stock_qty"] <= th,
            "low_stock_threshold": th, "expiry": expiry_info(p["expiration_date"], warning_days),
            "lot_model": "single_lot_per_product"}


def lot_lookup(conn: sqlite3.Connection, lot_no: str, warning_days: int) -> dict[str, Any]:
    lot = (lot_no or "").strip()
    if not lot:
        raise ApiError(422, errors.VALIDATION_ERROR, "lot_no is required")
    rows = conn.execute("SELECT * FROM products WHERE lot_no = ? ORDER BY product_id", (lot,)).fetchall()
    return {"lot_no": lot, "items": [{"product": _product(r), "expiry": expiry_info(r["expiration_date"], warning_days)}
                                     for r in rows],
            "lot_model": "single_lot_per_product",
            "note": "Matches the product row's current lot_no only. Stock is not tracked per LOT."}


# ------------------------------------------------------------------ PoC report
def report(conn: sqlite3.Connection, warning_days: int, days: int = 30) -> dict[str, Any]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="milliseconds")
    tx = conn.execute("SELECT tx_type, source, COUNT(*) AS n, SUM(quantity_delta) AS qty FROM inventory_transactions "
                      "WHERE created_at >= ? GROUP BY tx_type, source ORDER BY tx_type, source", (since,)).fetchall()
    rec = recognition_stats(conn)
    user = {}
    for kind, outcomes in rec["by_kind"].items():
        sel, rej, man = (outcomes.get("user_selected", 0), outcomes.get("user_rejected", 0),
                         outcomes.get("user_manual_fallback", 0))
        if sel + rej + man:
            user[kind] = {"selected": sel, "rejected": rej, "manual_fallback": man,
                          "selected_share": round(sel / (sel + rej + man), 3)}
    a = alerts(conn, warning_days)
    return {
        "period_days": days,
        "products": conn.execute("SELECT COUNT(*) FROM products").fetchone()[0],
        "transactions": [{"tx_type": r["tx_type"], "source": r["source"], "count": r["n"], "quantity_delta": r["qty"]}
                         for r in tx],
        "stock_counts": sum(r["n"] for r in tx if r["source"] == "stock_count"),
        "low_stock_count": len(a["low_stock"]), "expiry_alert_count": len(a["expiry"]),
        "recognition": rec, "user_choice_by_method": user,
        "note": "Observed counts in this database only. 'selected_share' is how often the wearer picked a "
                "suggestion; it is NOT a recognition accuracy measurement.",
    }
