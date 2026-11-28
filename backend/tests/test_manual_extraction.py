"""RAG-03 (pre-merge review): PDF layouts the text extractor may get wrong are flagged, never silently trusted,
and real manuals can be checked page by page with scripts/verify_manual.py. Generated DEMO PDFs only."""
from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

from backend.app.db import connect
from backend.app.services import manual_ingest as mi

from .test_guides import _app, ask, meta, pdf_bytes

pytest.importorskip("reportlab")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import verify_manual  # noqa: E402


def _image_page_pdf() -> bytes:
    from PIL import Image
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    buf = io.BytesIO()
    cv = canvas.Canvas(buf, pagesize=A4)
    cv.setFont("HYSMyeongJo-Medium", 11)
    cv.drawString(50, 800, "DEMO 가상 장치 X100 사용설명서 v3.0")
    cv.drawString(50, 780, "# 3. 연결")
    cv.drawString(50, 760, "1. 전용 앱을 엽니다.")
    cv.drawString(50, 740, "2. 전원 버튼을 3초간 누릅니다.")
    cv.showPage()
    cv.setFont("HYSMyeongJo-Medium", 11)
    cv.drawString(50, 800, "# 4. 그림 설명")
    img = Image.new("RGB", (300, 200), (200, 30, 30))
    cv.drawImage(ImageReader(img), 50, 500, width=300, height=200)
    cv.showPage()
    cv.save()
    return buf.getvalue()


TABLE = "# 8. 사양\n항목  값  단위\n무게  45  g\n크기  50  mm\n배터리  300  mAh\n작동 온도  10  40"
COLUMNS = "\n".join(["전원", "켜기", "버튼", "누름", "앱", "열기", "기기", "선택", "코드", "확인"])


def test_layout_flags():
    f = mi.layout_flags(["# 1. 구성품\nX100 본체 1개, 충전 거치대 1개가 들어 있습니다.", TABLE, COLUMNS, "p.4"], [0, 0, 0, 0])
    assert "1" not in f and f["2"] == ["table_like_layout"] and f["3"] == ["possible_multi_column"]
    assert f["4"] == ["very_little_text"]
    assert mi.layout_flags(["# 그림"], [2]) == {"1": ["image_based_content"]}


def test_flags_are_stored_and_answers_citing_a_flagged_page_say_so(tmp_path):
    c, s = _app(tmp_path)
    conn = connect(s.database_path)
    try:
        r = mi.register(conn, meta(manual_title="DEMO X100 사양서", manual_version="1.0", revision_date="2026-04-01",
                                   source_kind="demo_fixture"), pdf_bytes(["# 1. 개요\nDEMO 사양서입니다. 실제 제품 아님.", TABLE]),
                        "spec.pdf")
        r2 = mi.register(conn, meta(manual_title="DEMO X100 그림 안내", manual_version="3.0", revision_date="2026-05-01"),
                         _image_page_pdf(), "figure.pdf")
    finally:
        conn.close()
    assert r["document"]["layout_flags"] == {"2": ["table_like_layout"]} and any("layout warnings" in w for w in r["warnings"])
    assert r2["document"]["layout_flags"].get("2") == ["image_based_content"]
    with c:
        docs = c.get("/api/v1/guides/manuals?product_id=DEMO-X100").json()["items"]
        assert any(d.get("layout_flags") for d in docs)
        out = ask(c, "사양 배터리 무게 알려줘")
    assert out["answerable"] and [(ct["title"], ct["page"]) for ct in out["citations"]] == [("DEMO X100 사양서", 2)]
    assert any(w.startswith("page_extraction_uncertain: p.2 (table_like_layout)") for w in out["warnings"]), out["warnings"]


def test_verify_tool_page_shift_missing_text_and_cover(tmp_path, capsys):
    pdf = tmp_path / "m.pdf"
    pdf.write_bytes(pdf_bytes(["DEMO 가상 장치 X100 사용설명서 v1.0\n모델 X100", "# 3. 연결\n1. 전원 버튼을 3초간 누릅니다.",
                               None, "# 5. 보관\n상온에 보관합니다."]))
    exp = tmp_path / "expect.csv"
    exp.write_text("page,expected_text\n2,전원 버튼을 3초간 누릅니다\n3,상온에 보관합니다\n4,직사광선을 피하십시오\n",
                   encoding="utf-8")
    code = verify_manual.main(["--pdf", str(pdf), "--expect", str(exp), "--expect-model", "X100", "--expect-version", "1.0"])
    out = capsys.readouterr().out
    assert code == 1
    assert '"result": "PASS"' in out and "FAIL_PAGE_SHIFT" in out and "FAIL_NOT_EXTRACTED" in out
    assert '"page": 3, "chars": 0' in out                                       # blank page shown, not hidden
    ok = tmp_path / "ok.csv"
    ok.write_text("page,expected_text\n2,전원 버튼을 3초간 누릅니다\n4,상온에 보관합니다\n", encoding="utf-8")
    assert verify_manual.main(["--pdf", str(pdf), "--expect", str(ok), "--expect-model", "X100"]) == 0
    assert verify_manual.main(["--pdf", str(pdf), "--expect-model", "M350"]) == 1


def test_real_products_still_have_no_manual(tmp_path):
    c, s = _app(tmp_path)
    with c:
        for pid in ("HICARDI-M350", "CARESENS-AIR", "DR-NOON"):
            out = ask(c, "연결 방법 알려줘", product_id=pid)
            assert out["reason"] == "no_approved_manual" and out["steps"] == [] and out["verified_manual"] is False
