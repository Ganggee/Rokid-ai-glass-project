"""Check a REAL manual's extraction before approving it (pre-merge review RAG-03).

    python scripts/verify_manual.py --pdf private/manuals/hicardi-m350/manual.pdf --expect-model M350 --expect-version 1.2
    python scripts/verify_manual.py --document-id <id> --expect private/manuals/hicardi-m350/expect.csv

* prints one line per page: characters, layout warnings (table / multi-column / image-based / little text) and the
  first line, so a person can compare with the printed manual;
* --expect CSV (page,expected_text[,note]): each phrase you can read on that printed page must be found on that
  extracted page (spacing ignored). Found only on another page = page numbers shifted. Exit code 1 on any FAIL;
* --expect-model / --expect-version: must appear on the first 2 pages (cover / imprint) or match the DB record.
Nothing is uploaded or stored; the PDF stays where it is.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

import _bootstrap  # noqa: F401

from backend.app.services import manual_ingest as mi


def _n(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def pages_from_pdf(path: Path) -> tuple[list[str], dict[str, list[str]], dict]:
    ex = mi.extract_pdf(path.read_bytes())
    pages = mi.clean_pages(ex.pages)
    return pages, mi.layout_flags(pages, ex.images), {}


def pages_from_db(document_id: str) -> tuple[list[str], dict[str, list[str]], dict]:
    from backend.app.config import load_settings
    from backend.app.db import connect

    conn = connect(load_settings().database_path)
    try:
        d = conn.execute("SELECT * FROM manual_documents WHERE id = ?", (document_id,)).fetchone()
        if d is None:
            raise SystemExit(f"document {document_id} not found")
        pages = [""] * int(d["page_count"] or 0)
        for r in conn.execute("SELECT page_start, page_end, content FROM manual_chunks WHERE document_id = ? "
                              "ORDER BY chunk_index", (document_id,)).fetchall():
            for pg in range(r["page_start"], r["page_end"] + 1):
                if 0 < pg <= len(pages):
                    pages[pg - 1] += "\n" + r["content"]
        flags = json.loads(d["layout_flags"] or "{}") if "layout_flags" in d.keys() else {}
        return pages, flags, dict(d)
    finally:
        conn.close()


def check(pages: list[str], flags: dict, meta: dict, expect: Path | None, model: str | None,
          version: str | None) -> tuple[list[dict], bool]:
    out, ok = [], True
    for i, p in enumerate(pages, start=1):
        lines = [x.strip() for x in p.splitlines() if x.strip()]
        out.append({"page": i, "chars": sum(len(x) for x in lines), "flags": flags.get(str(i), []),
                    "first_line": lines[0][:80] if lines else "(no text)"})
    head = _n(" ".join(pages[:2]))
    for label, want, field in (("model", model, "model"), ("version", version, "manual_version")):
        if not want:
            continue
        good = _n(want) == _n(str(meta.get(field, ""))) if meta else _n(want) in head
        ok &= good
        out.append({"check": label, "expected": want, "result": "PASS" if good else "FAIL",
                    "where": "database record" if meta else "first 2 pages"})
    if expect:
        with expect.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                pg, text = int(row["page"]), row["expected_text"]
                on = 0 < pg <= len(pages) and _n(text) in _n(pages[pg - 1])
                elsewhere = [i for i, p in enumerate(pages, start=1) if i != pg and _n(text) in _n(p)]
                res = "PASS" if on else ("FAIL_PAGE_SHIFT" if elsewhere else "FAIL_NOT_EXTRACTED")
                ok &= on
                out.append({"check": "text", "page": pg, "expected": text[:60], "result": res, "found_on": elsewhere,
                            "page_flags": flags.get(str(pg), [])})
    return out, ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--pdf", type=Path)
    src.add_argument("--document-id")
    ap.add_argument("--expect", type=Path)
    ap.add_argument("--expect-model")
    ap.add_argument("--expect-version")
    a = ap.parse_args(argv)
    pages, flags, meta = pages_from_pdf(a.pdf) if a.pdf else pages_from_db(a.document_id)
    rows, ok = check(pages, flags, meta, a.expect, a.expect_model, a.expect_version)
    for r in rows:
        print(json.dumps(r, ensure_ascii=False))
    print("RESULT", "PASS" if ok else "FAIL", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
