"""Product photo -> candidate products.

Order (Task 1 P1-A):
  (1) QR/barcode decode + exact mapping (and the DEMO RDP1 label) -> ``matched``
  (2) OCR text (optional, Tesseract; languages checked against what is installed)
      + fuzzy match on product names/aliases -> ``candidates`` (source ``ocr``)
  (3) optional multimodal Vision step (services/vision_product.py) -> ``candidates`` (source ``vision``)
  otherwise ``unrecognized`` -> the HUD falls back to the manual product list.
Only a decoded, mapped code yields ``matched``. OCR and Vision results are candidates the wearer
must pick; a stock change still needs its own confirmation screen.
"""
from __future__ import annotations

import io
import shutil
import sqlite3
from typing import Any

from . import inventory_service as inv
from .qr_reader import decode_codes


def ocr_available() -> bool:
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


_LANGS_CACHE: set[str] | None = None


def ocr_languages() -> set[str]:
    """Installed Tesseract language packs (cached). Empty set when OCR is unavailable."""
    global _LANGS_CACHE
    if _LANGS_CACHE is None:
        try:
            import pytesseract

            _LANGS_CACHE = set(pytesseract.get_languages(config="")) if ocr_available() else set()
        except Exception:
            _LANGS_CACHE = set()
    return _LANGS_CACHE


def effective_ocr_lang(requested: str) -> tuple[str | None, list[str]]:
    """Return (lang string to use, missing languages). None when nothing usable is installed."""
    wanted = [x for x in (requested or "eng").split("+") if x]
    installed = ocr_languages()
    usable = [x for x in wanted if x in installed]
    missing = [x for x in wanted if x not in installed]
    if not usable and "eng" in installed:
        usable = ["eng"]
    return ("+".join(usable) if usable else None), missing


def capabilities(settings) -> dict[str, Any]:
    from . import vision_product

    lang, missing = effective_ocr_lang(settings.ocr_lang)
    return {
        "order": ["qr_barcode", "ocr", "vision", "manual_list"],
        "qr_barcode": {"available": True, "engine": "opencv", "schemes": ["exact", "RDP1 (DEMO)", "GS1 detected only"]},
        "ocr": {"enabled": settings.ocr_enabled, "available": ocr_available(), "configured_lang": settings.ocr_lang,
                "effective_lang": lang, "missing_langs": missing, "installed_langs": sorted(ocr_languages())},
        "vision": vision_product.status(settings),
        "note": "Only a decoded, mapped code is a match. OCR and Vision give candidates the wearer must pick and confirm.",
    }


def run_ocr(image_bytes: bytes, lang: str = "eng") -> str:
    import pytesseract
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img).convert("L")
        if max(img.size) > 2000:
            img.thumbnail((2000, 2000))
        return pytesseract.image_to_string(img, lang=lang, timeout=20)


def resolve_image(conn: sqlite3.Connection, image_bytes: bytes, *, ocr_enabled: bool, ocr_lang: str,
                  settings=None) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    codes = decode_codes(image_bytes)
    for code in codes:
        result = inv.resolve_code(conn, code["raw_value"], code["code_type"])
        ev = {"method": code["code_type"], "format": code["format"], "raw_value": code["raw_value"],
              "mapped": result["status"] == "matched"}
        scheme = (result.get("evidence") or [{}])[0]
        if scheme.get("method") in ("rdp1_demo_label", "gs1_detected_not_parsed"):
            ev["scheme"] = scheme
        evidence.append(ev)
        if result["status"] == "matched":
            inv.record_recognition(conn, code["code_type"], "matched")
            return {**result, "evidence": evidence, "candidate_source": None,
                    "message": "Matched by decoded code. Confirm before using stock."}
    if codes:
        inv.record_recognition(conn, codes[0]["code_type"], "none")
    else:
        inv.record_recognition(conn, "qr", "none")

    lang, missing = effective_ocr_lang(ocr_lang)
    if ocr_enabled and ocr_available() and lang:
        if missing:
            evidence.append({"method": "ocr", "warning": "ocr_lang_missing", "missing": missing, "used": lang})
        try:
            text = run_ocr(image_bytes, lang)
        except Exception as exc:  # OCR is best-effort
            inv.record_recognition(conn, "ocr", "error")
            evidence.append({"method": "ocr", "error": type(exc).__name__})
            text = ""
        clean = " ".join(text.split())
        if clean:
            evidence.append({"method": "ocr", "lang": lang, "text_excerpt": clean[:160]})
            candidates = [{**c, "source": "ocr"} for c in inv.match_products_by_text(conn, clean, limit=3)]
            if candidates:
                inv.record_recognition(conn, "ocr", "candidates")
                return {"status": "candidates", "product": None, "candidates": candidates, "evidence": evidence,
                        "candidate_source": "ocr",
                        "message": "OCR text suggests these products. The user must pick one; nothing is applied automatically."}
        inv.record_recognition(conn, "ocr", "none")
    else:
        inv.record_recognition(conn, "ocr", "unavailable")
        evidence.append({"method": "ocr", "status": "unavailable (disabled, Tesseract not installed, or no usable language)",
                         "missing": missing})

    if settings is not None:
        from . import vision_product

        v = vision_product.suggest(conn, image_bytes, settings)
        ev = {"method": "vision", "provider": v["provider"], "available": v["available"]}
        if v.get("error"):
            ev["error"] = v["error"]
        if v.get("ignored_ids"):
            ev["ignored_ids"] = v["ignored_ids"]
        evidence.append(ev)
        if not v["available"]:
            inv.record_recognition(conn, "vision", "unavailable")
        elif v.get("error"):
            inv.record_recognition(conn, "vision", "error")
        elif v["candidates"]:
            inv.record_recognition(conn, "vision", "candidates")
            return {"status": "candidates", "product": None, "candidates": v["candidates"], "evidence": evidence,
                    "candidate_source": "vision",
                    "message": "AI candidates from the photo (" + v["provider"] + "). Not a match: pick one, then confirm."}
        else:
            inv.record_recognition(conn, "vision", "none")
    return {"status": "unrecognized", "product": None, "candidates": [], "evidence": evidence, "candidate_source": None,
            "message": "No code, readable label or AI candidate. Choose the product from the list."}
