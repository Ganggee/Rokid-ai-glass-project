"""Camera results sent back by the glasses for a pending ``capture_image`` action (same session).

The server cannot open the RV101 camera; a tool returns action_required, the AIUI page takes the photo (and tries
the on-device BarcodeDetector for QR), then posts here. Each purpose reuses the existing pipeline:
  inventory_qr   -> device code -> resolve_code; else server QR/barcode decoder (qr_reader) -> resolve_code
  product_photo  -> image_recognition.resolve_image (codes -> OCR if installed -> VISION_PROVIDER e.g. gemini);
                    AI results are only CANDIDATES from the product table, the person picks one
  meal_before    -> new meal session, photo stored, food-name candidates (FOOD_VISION_PROVIDER)
  meal_after     -> after photo, items from the confirmed/recognised names, 2D area comparison (estimate)
  worklog_photo  -> attached to the current work-log draft (not analysed)
Every failure says which stage failed (QR not read / not registered / no candidate / upload / AI off).
"""
from __future__ import annotations

from typing import Any

from ..errors import ApiError
from ..services import image_recognition, meal_comparison, meal_recognition, qr_reader, worklog_service
from ..services import inventory_service as inv
from ..services.image_io import IncomingImage
from .tools.inventory import _name, _short, _unit
from .tools.registry import Outcome

PURPOSES = ("inventory_qr", "product_photo", "meal_before", "meal_after", "worklog_photo")


def _product_found(conn, p: dict[str, Any], how: str, session) -> Outcome:
    session.state.update(last_product=_short(p), last_candidates=[], domain="inventory")
    msg = f"{how}: {_name(p)} · 재고 {p['stock_qty']}{_unit(p)}. 사용 처리하려면 수량을 말씀하세요."
    return Outcome("data", message=msg, data={"product": _short(p), "identified_by": how})


def _evidence_reason(evidence: list[dict[str, Any]]) -> str:
    reasons = []
    for e in evidence:
        m = e.get("method")
        if m in ("qr", "barcode") and not e.get("mapped"):
            reasons.append(f"코드 '{str(e.get('raw_value'))[:24]}' 미등록")
        elif m == "ocr" and e.get("status"):
            reasons.append("OCR 미설치/꺼짐")
        elif m == "vision" and not e.get("available"):
            reasons.append(f"이미지 AI 꺼짐({e.get('provider')})")
        elif m == "vision" and e.get("error"):
            reasons.append(f"이미지 AI 오류({e['error']})")
    return ", ".join(reasons) or "코드·라벨·AI 후보 없음"


def handle(conn, settings, session, purpose: str, *, code: str | None, image: IncomingImage | None) -> Outcome:
    st = session.state
    st.pop("pending_action", None)
    if purpose == "inventory_qr":
        codes = [{"raw_value": code.strip(), "code_type": "auto", "source": "device"}] if code and code.strip() else []
        if not codes and image is not None:
            codes = [{**c, "source": "server"} for c in qr_reader.decode_codes(image.raw)]
        if not codes:
            inv.record_recognition(conn, "qr", "none")
            return Outcome("error", error_code="QR_NOT_READ", message="QR/바코드를 읽지 못했습니다. 코드에 더 가까이, 밝은 곳에서 다시 촬영하세요.",
                           data={"stage": "decode", "server_decoder_used": image is not None})
        for c in codes:
            r = inv.resolve_code(conn, c["raw_value"], c["code_type"])
            if r["status"] == "matched":
                inv.record_recognition(conn, "qr" if c["code_type"] == "auto" else c["code_type"], "matched")
                return _product_found(conn, r["product"], "QR 확인", session)
        inv.record_recognition(conn, "qr", "unmapped")
        return Outcome("error", error_code="QR_UNREGISTERED",
                       message=f"QR은 읽었지만 등록되지 않은 코드입니다 ({codes[0]['raw_value'][:30]}). 목록에서 제품을 선택하세요.",
                       data={"stage": "mapping", "raw_value": codes[0]["raw_value"][:200], "decoded_by": codes[0]["source"]})
    if image is None:
        raise ApiError(422, "IMAGE_REQUIRED", "This purpose needs an image")
    if purpose == "product_photo":
        r = image_recognition.resolve_image(conn, image.raw, ocr_enabled=settings.ocr_enabled, ocr_lang=settings.ocr_lang,
                                            settings=settings)
        if r["status"] == "matched":
            return _product_found(conn, r["product"], "코드 확인", session)
        if r["status"] == "candidates" and r["candidates"]:
            cands = [c["product"] for c in r["candidates"]]
            st["last_candidates"] = [_short(p) for p in cands]
            src = "AI 이미지 추정" if r.get("candidate_source") == "vision" else "라벨 글자(OCR)"
            msg = f"{src} 후보: " + ", ".join(f"{i + 1}) {_name(p)}" for i, p in enumerate(cands)) + ". 어느 제품인가요?"
            return Outcome("clarify", message=msg, data={"candidate_source": r.get("candidate_source"),
                                                         "evidence": r["evidence"]},
                           clarification={"question": "어느 제품인가요?",
                                          "options": [{"label": _name(p), "value": p["product_id"]} for p in cands]})
        return Outcome("error", error_code="PRODUCT_NOT_IDENTIFIED",
                       message=f"제품을 식별하지 못했습니다 ({_evidence_reason(r['evidence'])}). 다시 촬영하거나 제품명을 말씀하세요.",
                       data={"stage": "identify", "evidence": r["evidence"]})
    if purpose == "meal_before":
        sid = meal_comparison.create_session(conn, "agent")["id"]
        meal_comparison.save_photo(conn, settings.upload_dir, sid, "before", image)
        st.update(domain="meal", meal_session_id=sid, meal_analyzed=False, meal_recognized=[])
        rec = meal_recognition.recognize(conn, settings, settings.upload_dir, sid, source="external_vlm")
        names = [f["label_ko"] for f in rec["foods"]]
        st["meal_recognized"] = names
        st["meal_recognition_id"] = rec["recognition_id"]
        if names:
            tag = " [DEMO]" if rec["is_demo"] else ""
            msg = f"식전 사진 저장. AI 추정 음식{tag}: {', '.join(names)} (확인 필요). 식사 후 '식후 사진 찍어줘'라고 말씀하세요."
        else:
            why = "음식 인식 AI 꺼짐" if rec["recognition_source"] == "manual" else f"인식 결과 없음({rec['status']})"
            msg = f"식전 사진 저장. {why}. 드실 음식 이름을 말씀해 주세요."
        return Outcome("data", message=msg, data={"meal_session_id": sid, "foods": names, "ai_mode": rec["ai_mode"],
                                                  "is_demo": rec["is_demo"], "warnings": rec["warnings"]})
    if purpose == "meal_after":
        sid = st.get("meal_session_id")
        if not sid:
            return Outcome("error", error_code="BEFORE_PHOTO_REQUIRED", message="식전 사진이 없습니다. 식전 사진부터 촬영하세요.")
        meal_comparison.save_photo(conn, settings.upload_dir, sid, "after", image)
        names = st.get("meal_recognized") or []
        if not meal_comparison.get_session(conn, sid).get("items"):
            if not names:
                return Outcome("clarify", message="식후 사진 저장. 비교할 음식 이름이 없습니다. 드신 음식 이름을 말씀해 주세요.",
                               error_code="FOOD_LABELS_REQUIRED", clarification={"question": "어떤 음식이었나요?", "options": []})
            meal_comparison.set_items(conn, sid, [{"label": n, "recognition_source": "external_vlm", "ai_label": n,
                                                    "recognition_id": st.get("meal_recognition_id")} for n in names])
        res = meal_comparison.analyze(conn, settings.upload_dir, sid)
        st["meal_analyzed"] = True
        parts = []
        for f in res["foods"]:
            r = f.get("estimated_consumed_ratio")
            parts.append(f"{f['label']} " + (f"약 {round(r * 100)}% 섭취" if r is not None else "섭취량 계산 불가"))
        msg = ("식후 비교(2D 사진 추정, 실제 무게 아님): " + ", ".join(parts) +
               ". 식사일지에 저장하려면 끼니를 말씀해 주세요.")
        return Outcome("data", message=msg, data={"meal_session_id": sid, "foods": [
            {k: f.get(k) for k in ("label", "estimated_consumed_ratio", "estimated_consumed_grams", "kcal", "intake_status")}
            for f in res["foods"]], "is_estimate": True})
    if purpose == "worklog_photo":
        wid = st.get("worklog_id")
        if not wid:
            return Outcome("error", error_code="NO_DRAFT", message="작성 중인 업무일지가 없습니다. 업무 내용을 먼저 말씀해 주세요.")
        p = worklog_service.add_photo(conn, settings, wid, image, captured_at=None, source="glasses")
        n = conn.execute("SELECT COUNT(*) FROM worklog_photos WHERE worklog_id = ?", (wid,)).fetchone()[0]
        return Outcome("data", message=f"사진을 업무일지에 첨부했습니다 ({n}장). 사진 내용은 AI로 분석하지 않았습니다.",
                       data={"worklog_id": wid, "photo_id": p.get("photo_id") or p.get("id"), "photos": n,
                             "duplicate": bool(p.get("duplicate"))})
    raise ApiError(422, "UNKNOWN_PURPOSE", f"purpose must be one of {', '.join(PURPOSES)}")
