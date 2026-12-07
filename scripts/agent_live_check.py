"""Live check of the Gemini provider (LIVE API level). Run on the server after setting .env:

    LLM_PROVIDER=gemini
    LLM_MODEL=<current Gemini Flash model id>
    GEMINI_API_KEY=<key>          # server .env only; never in AIUI code, the AIX file or Git

    python scripts/agent_live_check.py            # 4 small calls, DEMO text only, prints no key
    python scripts/agent_live_check.py --skip-bad-model

Checks: (1) function calling returns a tool call with arguments, (2) structured JSON output follows a schema,
(3) image input is accepted, (4) an unknown model id is reported as model_unavailable/bad_request (not success).
Without a key it prints BLOCKED: GEMINI_API_KEY REQUIRED and exits 2. Nothing is written to any database.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import _bootstrap  # noqa: F401

from backend.app.agent.llm.base import ImagePart, LLMError, Message, ToolSpec
from backend.app.config import load_settings


def _png_red() -> bytes:
    import cv2
    import numpy as np

    img = np.zeros((64, 64, 3), np.uint8)
    img[:, :] = (0, 0, 255)  # BGR red
    ok, buf = cv2.imencode(".jpg", img)
    return buf.tobytes()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--skip-bad-model", action="store_true")
    args = p.parse_args(argv)
    s = load_settings()
    if s.llm_provider != "gemini" or not s.gemini_api_key or not s.llm_model:
        print("BLOCKED: GEMINI_API_KEY REQUIRED (LLM_PROVIDER=gemini, LLM_MODEL and GEMINI_API_KEY must be set in .env)")
        return 2
    from backend.app.agent.llm.gemini import GeminiProvider

    prov = GeminiProvider(s.gemini_api_key, s.llm_model, s.llm_timeout_seconds, s.llm_temperature)
    results = []

    def run(name, fn):
        t0 = time.monotonic()
        try:
            detail = fn()
            ok = True
        except LLMError as exc:
            ok, detail = False, f"LLMError {exc.kind}: {exc.message[:160]}"
        except Exception as exc:  # report, never crash the whole check
            ok, detail = False, f"{type(exc).__name__}: {str(exc)[:160]}"
        ms = int((time.monotonic() - t0) * 1000)
        results.append({"check": name, "ok": ok, "ms": ms, "detail": detail})
        print(f"{'PASS' if ok else 'FAIL'}  {name:<18} {ms:>6} ms  {detail}")

    tool = ToolSpec("inventory_get_stock", "Current stock of ONE product. Read only.",
                    {"type": "object", "properties": {"product_id": {"type": "string", "enum": ["NW400-DEMO", "HICARDI-PATCH"]}},
                     "required": ["product_id"]})

    def fc():
        r = prov.chat("당신은 재고 도우미입니다. 재고 질문에는 반드시 도구를 호출하세요. 제품: NW400-DEMO=NW400 안저카메라(DEMO)",
                      [Message(role="user", text="NW400 재고 몇 개 남았어?")], [tool])
        if not r.tool_calls:
            raise AssertionError(f"no tool call (text: {r.text[:80]!r})")
        c = r.tool_calls[0]
        assert c.name == "inventory_get_stock" and c.args.get("product_id") == "NW400-DEMO", (c.name, c.args)
        return f"{c.name}({json.dumps(c.args)}) tokens in/out {r.usage.input_tokens}/{r.usage.output_tokens}"

    def js():
        schema = {"type": "object", "properties": {"meal_type": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]},
                                                   "foods": {"type": "array", "items": {"type": "string"}}},
                  "required": ["meal_type", "foods"]}
        data, r = prov.generate_json("한국어 식사 문장을 구조화하세요. 말하지 않은 음식은 넣지 마세요.",
                                     "오늘 점심에 제육볶음이랑 밥 반 공기 먹었어", schema)
        assert data.get("meal_type") == "lunch" and any("제육" in f for f in data.get("foods", [])), data
        return json.dumps(data, ensure_ascii=False)

    def img():
        r = prov.generate_text("Answer with one English color word.", "What is the main color of this image?",
                               images=[ImagePart("image/jpeg", _png_red())], json_mode=False)
        assert "red" in r.text.lower(), r.text
        return r.text.strip()[:40]

    run("function_calling", fc)
    run("structured_json", js)
    run("image_input", img)
    if not args.skip_bad_model:
        def bad():
            try:
                GeminiProvider(s.gemini_api_key, "gemini-0-not-a-model", 15).generate_text("x", "ping")
            except LLMError as exc:
                assert exc.kind in ("model_unavailable", "bad_request"), exc.kind
                return f"reported as {exc.kind} (expected)"
            raise AssertionError("an unknown model id returned a reply")
        run("bad_model_error", bad)
    print(json.dumps({"level": "LIVE API", "model": s.llm_model, "passed": sum(r["ok"] for r in results),
                      "total": len(results)}, ensure_ascii=False))
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
