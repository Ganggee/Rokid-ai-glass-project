"""Work-log exports (Task 4): CSV (UTF-8 BOM for Excel), XLSX, ZIP (CSV + XLSX + photos), optional PDF.

Every text cell that starts with = + - @ TAB or CR is prefixed with an apostrophe, so a transcript such as
"=HYPERLINK(...)" is shown as text and never evaluated by Excel / LibreOffice (CSV formula injection).
"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from typing import Any

from .. import errors
from ..errors import ApiError

COLUMNS = (
    ("id", "기록 ID"), ("work_date", "작업일"), ("record_status", "상태"), ("work_type", "작업 유형"),
    ("products", "제품"), ("location", "장소"), ("assignee", "담당"), ("observations", "관찰"),
    ("actions_completed", "완료 조치"), ("follow_up_actions", "후속 조치"), ("actions_unclear", "완료 여부 확인 필요"),
    ("summary", "요약"), ("raw_transcript", "음성 원문"), ("edited_transcript", "수정본"),
    ("transcription_method", "입력 방식"), ("structure_source", "정리 방식"), ("photo_count", "사진 수"),
    ("photo_ids", "사진 ID"), ("version", "버전"), ("confirmed_at", "확정 시각(UTC)"), ("author_id", "작성자(가명)"),
    ("is_demo", "DEMO"),
)
_DANGER = ("=", "+", "-", "@", "\t", "\r")


def safe(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Y" if v else "N"
    if isinstance(v, (int, float)):
        return v
    s = str(v).replace("\r\n", "\n")
    return "'" + s if s.startswith(_DANGER) else s


def rows(conn, logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for d in logs:
        r = conn.execute("SELECT * FROM worklogs WHERE id = ?", (d["id"],)).fetchone()
        s = json.loads(r["structured_json"] or "{}")
        photos = [p["id"] for p in conn.execute("SELECT id FROM worklog_photos WHERE worklog_id = ? ORDER BY position",
                                                (d["id"],)).fetchall()]
        out.append({
            "id": r["id"], "work_date": r["work_date"], "record_status": s.get("status"), "work_type": r["work_type"],
            "products": ", ".join(s.get("product_candidates") or []), "location": s.get("location"),
            "assignee": s.get("assignee"),
            **{k: " / ".join(s.get(k) or []) for k in ("observations", "actions_completed", "follow_up_actions",
                                                        "actions_unclear")},
            "summary": s.get("summary"), "raw_transcript": r["raw_transcript"], "edited_transcript": r["edited_transcript"],
            "transcription_method": r["transcription_method"], "structure_source": r["structure_source"],
            "photo_count": len(photos), "photo_ids": " ".join(photos), "version": r["version"],
            "confirmed_at": r["confirmed_at"], "author_id": r["author_id"], "is_demo": bool(r["is_demo"]),
        })
    return out


def to_csv(data: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([label for _, label in COLUMNS])
    for row in data:
        w.writerow([safe(row[k]) for k, _ in COLUMNS])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def to_xlsx(data: list[dict[str, Any]]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "worklogs"
    ws.append([label for _, label in COLUMNS])
    for row in data:
        ws.append([safe(row[k]) for k, _ in COLUMNS])
        for c in ws[ws.max_row]:
            if isinstance(c.value, str):
                c.data_type = "s"  # never a formula, even without the apostrophe
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_zip(conn, settings, data: list[dict[str, Any]], include_photos: bool = True) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("worklogs.csv", to_csv(data))
        z.writestr("worklogs.xlsx", to_xlsx(data))
        n = 0
        if include_photos:
            for row in data:
                for p in conn.execute("SELECT * FROM worklog_photos WHERE worklog_id = ? ORDER BY position",
                                      (row["id"],)).fetchall():
                    if p["file_path"] and (settings.upload_dir / p["file_path"]).is_file():
                        z.write(settings.upload_dir / p["file_path"], f"photos/{row['id']}/{p['position'] + 1}_{p['id']}.jpg")
                        n += 1
        z.writestr("README.txt", "Work log export (Rokid PoC). DEMO data unless stated otherwise.\n"
                   f"photos included: {n} (EXIF/GPS removed at upload; purged files are not included)\n")
    return out.getvalue()


def to_pdf(data: list[dict[str, Any]]) -> bytes:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    except ImportError:
        raise ApiError(501, "PDF_UNAVAILABLE", "PDF export needs the optional 'reportlab' package; use csv/xlsx")
    from xml.sax.saxutils import escape

    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    st = ParagraphStyle("k", fontName="HYSMyeongJo-Medium", fontSize=9.5, leading=13)
    h = ParagraphStyle("h", parent=st, fontSize=12, leading=16)
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, title="Work log export")
    flow = [Paragraph("현장 업무일지 (PoC)", h), Spacer(1, 6)]
    for row in data:
        flow.append(Paragraph(escape(f"{row['work_date']} · {row['work_type'] or ''} · {row['record_status'] or ''}"
                                     + (" · DEMO" if row["is_demo"] else "")), h))
        for k, label in COLUMNS[4:13]:
            if row.get(k):
                flow.append(Paragraph(escape(f"{label}: {row[k]}"), st))
        flow.append(Paragraph(escape(f"사진 {row['photo_count']}장 (PDF에는 포함하지 않음) · v{row['version']} · {row['id']}"), st))
        flow.append(Spacer(1, 10))
    doc.build(flow)
    return out.getvalue()


def check_format(fmt: str) -> None:
    if fmt not in ("csv", "xlsx", "zip", "pdf"):
        raise ApiError(422, errors.VALIDATION_ERROR, "format must be csv | xlsx | zip | pdf")
