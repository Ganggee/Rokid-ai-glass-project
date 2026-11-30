"""Register user-guide manuals for the RAG assistant (Task 3).

    python scripts/import_manuals.py --demo                                  # DEMO virtual-device fixtures
    python scripts/import_manuals.py --manifest private/manuals/manifest.csv # real, approved manuals (git-ignored)
    python scripts/import_manuals.py --manifest ... --ocr                    # OCR scanned PDFs (tesseract kor)
    python scripts/import_manuals.py --list
    python scripts/import_manuals.py --approve <document_id> | --reject <id> | --deactivate <id>

Manifest columns (docs/task3-manual-input-template.csv):
    product_id,model,manual_title,version,revision_date,language,source_kind,approval_status,file_path,sha256
file_path is relative to the manifest. sha256 (optional) must match the file. Real products need
approval_status=approved to be answered from; 'demo' is accepted only for DEMO-* products.
Never put real manuals in the repository: it is public. Keep them under private/ (git-ignored).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import _bootstrap  # noqa: F401

from backend.app.config import REPO_ROOT, load_settings
from backend.app.db import connect, init_db
from backend.app.services import manual_ingest as mi

COLUMNS = ("product_id", "model", "manual_title", "version", "revision_date", "language", "source_kind",
           "approval_status", "file_path", "sha256")
DEMO_MANIFEST = REPO_ROOT / "sample-data" / "manuals-demo" / "manifest.csv"


def import_manifest(conn, manifest: Path, ocr: bool = False) -> list[dict]:
    out = []
    with manifest.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise SystemExit(f"manifest is missing columns: {', '.join(missing)}")
        for n, row in enumerate(reader, start=2):
            path = (manifest.parent / (row["file_path"] or "").strip()).resolve()
            item = {"row": n, "file": Path(row["file_path"] or "").name}
            if not path.is_file():
                item.update(result="error", code="FILE_NOT_FOUND")
                out.append(item)
                continue
            meta = mi.ManualMeta(product_id=row["product_id"].strip().upper(), model=row["model"].strip(),
                                 manual_title=row["manual_title"].strip(), manual_version=row["version"].strip(),
                                 revision_date=(row["revision_date"] or "").strip() or None,
                                 language=(row["language"] or "").strip() or None,
                                 source_kind=(row["source_kind"] or "pdf").strip(),
                                 approval_status=(row["approval_status"] or "pending").strip(),
                                 expected_sha256=(row["sha256"] or "").strip() or None)
            try:
                r = mi.register(conn, meta, path.read_bytes(), path.name, ocr=ocr)
            except mi.IngestError as exc:
                item.update(result="error", code=exc.code, message=str(exc))
            else:
                d = r["document"]
                item.update(result=r["result"], document_id=d["id"], active=d["active"], chunks=d["chunk_count"],
                            missing_pages=d["missing_pages"], quarantined=d["quarantined_chunks"], replaced=r.get("replaced"),
                            older_version=r.get("older_version"))
            out.append(item)
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--manifest", type=Path)
    g.add_argument("--demo", action="store_true")
    g.add_argument("--list", action="store_true")
    g.add_argument("--approve")
    g.add_argument("--reject")
    g.add_argument("--deactivate")
    p.add_argument("--ocr", action="store_true", help="OCR PDFs that have no text layer")
    a = p.parse_args(argv)
    settings = load_settings()
    conn = connect(settings.database_path)
    try:
        init_db(conn)
        if a.list:
            rows = conn.execute("SELECT id, product_id, model, manual_title, manual_version, approval_status, active, "
                                "status, chunk_count, source_filename FROM manual_documents ORDER BY product_id").fetchall()
            print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=1))
            return 0
        try:
            if a.approve:
                print(json.dumps(mi.set_approval(conn, a.approve, "approved"), ensure_ascii=False, indent=1))
                return 0
            if a.reject:
                print(json.dumps(mi.set_approval(conn, a.reject, "rejected"), ensure_ascii=False, indent=1))
                return 0
            if a.deactivate:
                print(json.dumps(mi.deactivate(conn, a.deactivate), ensure_ascii=False, indent=1))
                return 0
        except mi.IngestError as exc:
            print(f"ERROR {exc.code}: {exc}", file=sys.stderr)
            return 2
        res = import_manifest(conn, DEMO_MANIFEST if a.demo else a.manifest, ocr=a.ocr or settings.guide_ocr)
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 1 if any(r["result"] == "error" for r in res) else 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
