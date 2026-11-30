"""QR / barcode content schemes (Task 1 P1-A).

What a real label encodes (product type, LOT, serial, GTIN) is NOT VERIFIED — no real label has
been provided. Rules:

1. ``exact``  — the whole decoded string equals a mapped value in ``product_codes`` (qr/barcode)
   or a product_id. This is the default and the only scheme that applies to unknown formats.
2. ``RDP1``   — a DEMO structured label defined by this PoC, never a real-world standard:
   ``RDP1|P=<product_id>|L=<lot>|S=<serial>|E=<yyyy-mm-dd>`` (P required, others optional).
   Used to exercise LOT / serial / expiry handling before real labels exist.
3. GS1 element strings / Digital Link (``(01)…``, ``]C1…``, ``https://id.gs1.org/01/…``) are only
   *detected* and reported as ``gs1_detected_not_parsed``; they are not interpreted until a real
   label is confirmed.
"""
from __future__ import annotations

import re
from typing import Any

RDP1_PREFIX = "RDP1|"
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_GS1 = re.compile(r"^(\(\d{2,4}\)|\]C1|\]d2|\]Q3|https?://id\.gs1\.org/)", re.I)


def parse_rdp1(value: str) -> dict[str, Any] | None:
    """Parse the DEMO label. Returns None when the string is not RDP1 or is malformed."""
    if not value.startswith(RDP1_PREFIX):
        return None
    fields: dict[str, str] = {}
    for part in value[len(RDP1_PREFIX):].split("|"):
        if "=" not in part:
            return None
        k, v = part.split("=", 1)
        k, v = k.strip().upper(), v.strip()
        if k not in ("P", "L", "S", "E") or not v or k in fields:
            return None
        fields[k] = v
    if "P" not in fields or ("E" in fields and not _DATE.match(fields["E"])):
        return None
    return {"scheme": "RDP1", "is_demo_scheme": True, "product_id": fields["P"], "lot_no": fields.get("L"),
            "serial": fields.get("S"), "expiration_date": fields.get("E")}


def looks_like_gs1(value: str) -> bool:
    return bool(_GS1.match(value.strip()))
