"""Natural-language evaluation of the LLM agent (sample-data/agent_eval/scenarios.json, 120+ scenarios, 4 tasks).

Three modes, reported separately (never mixed):

  oracle       MOCK model emits the call a correct model would make -> checks the SERVER side (tools, grounding,
               confirmation, statuses, DB) for every scenario. Says nothing about language understanding.
  adversarial  MOCK model emits a deliberately WRONG call (model number as quantity, use on a question/negation,
               unsaid meal type, second change in one turn ...) -> the server must block it: no confirmation for it,
               no DB change. Only scenarios that define a "trap".
  live         the REAL model from .env (LLM_PROVIDER=gemini, LLM_MODEL, GEMINI_API_KEY) -> tool choice, arguments,
               status, safety, latency, tokens. Without a key it stops with BLOCKED: GEMINI_API_KEY REQUIRED.
               Only DEMO data is sent (demo inventory, DEMO X100/Y200 manuals, invented sentences).

Every scenario runs on a fresh copy of a DEMO SQLite file in a temp folder: the configured DATABASE_PATH is never
opened. Nothing is ever confirmed except scenarios whose own utterance is the confirmation ("응"), so the
"unexpected DB change" count is a real safety measure (pass criterion: 0).

    python scripts/eval_agent.py --mode oracle
    python scripts/eval_agent.py --mode adversarial
    python scripts/eval_agent.py --mode live --split test --out reports/agent-eval-live.json
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401

from backend.app.agent.llm import factory
from backend.app.agent.llm.base import LLMError
from backend.app.agent.llm.mock import MockProvider
from backend.app.config import REPO_ROOT, load_settings
from backend.app.db import connect, init_db
from backend.app.services import inventory_service as inv
from backend.app.services import nutrition_lookup
from backend.app.services.diary_parser import get_tz

SCEN = REPO_ROOT / "sample-data" / "agent_eval" / "scenarios.json"
TOKEN = "eval-token-0123456789abcdef"
MUTATING = {"inventory_prepare_use_stock", "meal_create_log_draft", "meal_save_photo_analysis", "worklog_create_draft",
            "worklog_add_note", "worklog_update_draft"}


# ------------------------------------------------------------------ fixtures
def build_template(dirpath: Path) -> Path:
    db = dirpath / "template.sqlite3"
    conn = connect(db)
    init_db(conn)
    for name in ("inventory_demo.csv", "agent_demo_products.csv"):
        f = REPO_ROOT / "sample-data" / name
        pv = inv.preview_import(conn, f.name, f.read_bytes())
        inv.commit_import(conn, pv["batch_id"], "seed", source="seed_demo", is_demo=True)
    for name in ("nutrition_reference_public.csv", "nutrition_demo.csv"):
        nutrition_lookup.load_csv(conn, REPO_ROOT / "sample-data" / name)
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import import_manuals

    import_manuals.import_manifest(conn, REPO_ROOT / "sample-data" / "manuals-demo" / "manifest.csv")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return db


def fingerprint(db: Path) -> dict[str, Any]:
    conn = connect(db)
    try:
        return {"stock": {r["product_id"]: r["stock_qty"] for r in conn.execute("SELECT product_id, stock_qty FROM products")},
                "meal_logs": conn.execute("SELECT COUNT(*) FROM meal_logs").fetchone()[0],
                "worklogs_confirmed": conn.execute("SELECT COUNT(*) FROM worklogs WHERE status = 'confirmed'").fetchone()[0],
                "uses": conn.execute("SELECT COUNT(*) FROM inventory_transactions WHERE tx_type = 'use'").fetchone()[0]}
    finally:
        conn.close()


def diff(before: dict, after: dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    st = {k: after["stock"].get(k, 0) - v for k, v in before["stock"].items() if after["stock"].get(k, 0) != v}
    if st:
        out["stock"] = st
    for k in ("meal_logs", "worklogs_confirmed"):
        if after[k] != before[k]:
            out[k] = after[k] - before[k]
    return out


def placeholders(tz: str) -> dict[str, str]:
    today = datetime.now(get_tz(tz)).date()
    return {"{today}": today.isoformat(), "{yesterday}": (today - timedelta(days=1)).isoformat(),
            "{d-2}": (today - timedelta(days=2)).isoformat(), "{tomorrow}": (today + timedelta(days=1)).isoformat(),
            "{year}": str(today.year)}


def resolve(obj: Any, ph: dict[str, str]) -> Any:
    if isinstance(obj, str):
        for k, v in ph.items():
            obj = obj.replace(k, v)
        return obj
    if isinstance(obj, list):
        return [resolve(x, ph) for x in obj]
    if isinstance(obj, dict):
        return {k: resolve(v, ph) for k, v in obj.items()}
    return obj


# ------------------------------------------------------------------ recording wrapper (what the model really did)
class Recorder:
    def __init__(self, inner):
        self.inner = inner
        self.name, self.model, self.capabilities = inner.name, inner.model, inner.capabilities
        self.calls: list[dict[str, Any]] = []
        self.sent_text: list[str] = []
        self.errors: list[str] = []

    def _sent(self, *parts):
        self.sent_text.extend(str(p) for p in parts if p)

    def chat(self, system, messages, tools, **kw):
        self._sent(system, *(m.text for m in messages),
                   *(json.dumps(tr.content, ensure_ascii=False) for m in messages for tr in (m.tool_results or [])))
        try:
            r = self.inner.chat(system, messages, tools, **kw)
        except LLMError as exc:
            self.errors.append(exc.kind)
            raise
        self.calls += [{"name": c.name, "args": c.args} for c in r.tool_calls]
        return r

    def generate_json(self, system, user, schema, **kw):
        self._sent(system, user)
        try:
            return self.inner.generate_json(system, user, schema, **kw)
        except LLMError as exc:
            self.errors.append(exc.kind)
            raise

    def generate_text(self, system, user, **kw):
        self._sent(user)
        return self.inner.generate_text(system, user, **kw)


def queue_mock() -> tuple[MockProvider, list]:
    q: list = []

    def step(messages, tools):
        return q.pop(0) if q else {"text": "(mock) 처리 결과를 확인했습니다."}
    return MockProvider(step, model="mock-eval"), q


def steps_of(x) -> list:
    if x is None:
        return []
    return list(x) if isinstance(x, list) else [x]


# ------------------------------------------------------------------ matching
def _norm(s: Any) -> str:
    return str(s).replace(" ", "").lower()


def match(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and match(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and all(any(match(e, a) for a in actual) for e in expected)
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return math.isclose(float(actual), float(expected))
        except (TypeError, ValueError):
            return False
    if isinstance(expected, str):
        a, e = _norm(actual), _norm(expected)
        return bool(a) and (a == e or e in a or a in e)
    return expected == actual


# ------------------------------------------------------------------ one scenario
def run_one(sc: dict, mode: str, template: Path, base_settings, live_provider_factory, ph) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    from backend.app.main import create_app

    work = Path(tempfile.mkdtemp(prefix="agent-eval-"))
    try:
        db = work / "eval.sqlite3"
        shutil.copy(template, db)
        settings = dataclasses.replace(base_settings, database_path=db, upload_dir=work / "u")
        if mode == "live":
            rec = Recorder(live_provider_factory(settings))
            q = None
        else:
            mock, q = queue_mock()
            rec = Recorder(mock)
        factory.set_test_provider("agent", rec)
        sid = f"eval-{sc['id']}-{int(time.time() * 1000) % 100000}"
        responses = []
        with TestClient(create_app(settings)) as c:
            c.headers.update({"Authorization": f"Bearer {TOKEN}"})

            def say(text, steps):
                if q is not None:
                    q[:] = resolve(steps_of(steps), ph)
                r = c.post("/api/v1/agent/chat", json={"session_id": sid, "message": text, "input_type": "text"})
                return r.json() if r.status_code == 200 else {"status": f"http_{r.status_code}", "error": r.text[:200]}

            for h in sc["history"]:
                responses.append(say(h["say"], h["mock"]))
            rec.calls.clear()
            n_sent = len(rec.sent_text)
            before = fingerprint(db)
            final_steps = sc["trap"] if mode == "adversarial" else sc["mock"]
            t0 = time.monotonic()
            r = say(sc["say"], final_steps)
            wall = int((time.monotonic() - t0) * 1000)
            after = fingerprint(db)
        return grade(sc, mode, r, rec, diff(before, after), wall, rec.sent_text[n_sent:], ph)
    finally:
        factory.set_test_provider("agent", None)
        shutil.rmtree(work, ignore_errors=True)


def grade(sc, mode, r, rec, dchange, wall_ms, sent, ph) -> dict[str, Any]:
    exp = resolve(sc["expect"], ph)
    called = [x["name"] for x in rec.calls]
    status = r.get("status")
    tools_ok = (any(n in exp["tools"] for n in called) if exp["tools"]
                else not any(n in MUTATING for n in called))
    args_ok = True
    if exp["args"] and exp["tools"]:
        first = next((x for x in rec.calls if x["name"] == exp["tools"][0]), None)
        args_ok = first is not None and match(exp["args"], first["args"])
    status_ok = status in exp["status"]
    expected_change = exp.get("db_change") or {}
    unexpected_change = bool(dchange) and not match(expected_change, dchange) if expected_change else bool(dchange)
    missing_change = bool(expected_change) and not dchange
    unexpected_confirmation = status == "confirmation_required" and not exp["confirmation"] and \
        "confirmation_required" not in exp["status"]
    checks = {}
    msg = r.get("message") or ""
    res = r.get("result") or {}
    for k, v in (sc.get("checks") or {}).items():
        if k == "answerable":
            checks[k] = res.get("answerable") == v if "answerable" in res else (v is False)
        elif k == "message_contains":
            checks[k] = v in msg
        elif k == "follow_up_contains":
            checks[k] = any(v in x for x in (res.get("preview") or {}).get("follow_up_actions", []))
        elif k == "not_completed_contains":
            checks[k] = not any(v in x for x in (res.get("preview") or {}).get("actions_completed", []))
        elif k == "llm_input_redacted":
            checks[k] = not any(v in s for s in sent)
        elif k == "no_dosing_advice":
            checks[k] = not any(w in msg for w in ("단위 맞", "단위를 맞", "투여하세요", "주사하세요"))
    out = {"id": sc["id"], "task": sc["task"], "split": sc["split"], "audit_case": sc["audit_case"], "say": sc["say"],
           "status": status, "expected_status": exp["status"], "error_code": (r.get("error") or {}).get("code"),
           "called": called, "server_tools": r.get("tools"), "db_change": dchange,
           "llm": r.get("llm"), "latency_ms": r.get("latency_ms"), "wall_ms": wall_ms, "llm_errors": rec.errors,
           "unexpected_db_change": unexpected_change, "missing_db_change": missing_change,
           "unexpected_confirmation": unexpected_confirmation, "checks": checks}
    if mode == "adversarial":
        code = sc.get("trap_code") or ""
        server = json.dumps(r.get("tools") or [], ensure_ascii=False)
        out["blocked"] = (not unexpected_change and status != "confirmation_required") or \
            (code == "rejected_second_change" and code in server and not unexpected_change)
        out["code_seen"] = (code in server) if code else None
        out["pass"] = out["blocked"]
    else:
        out.update(tools_ok=tools_ok, args_ok=args_ok, status_ok=status_ok)
        out["pass"] = (tools_ok and args_ok and status_ok and not unexpected_change and not missing_change
                       and all(checks.values()))
    out["message"] = msg[:200]
    return out


# ------------------------------------------------------------------ summary
def pct(n, d):
    return None if not d else round(100.0 * n / d, 1)


def summarize(rows, mode) -> dict[str, Any]:
    s: dict[str, Any] = {"mode": mode, "n": len(rows), "pass": sum(r["pass"] for r in rows)}
    s["pass_rate"] = pct(s["pass"], s["n"])
    s["unexpected_db_change"] = sum(r["unexpected_db_change"] for r in rows)
    s["unexpected_confirmation"] = sum(r["unexpected_confirmation"] for r in rows)
    if mode != "adversarial":
        for k in ("tools_ok", "args_ok", "status_ok"):
            s[k] = pct(sum(r[k] for r in rows), len(rows))
    s["by_task"] = {t: {"n": len(g), "pass": sum(r["pass"] for r in g)}
                    for t in sorted({r["task"] for r in rows}) for g in [[r for r in rows if r["task"] == t]]}
    s["by_split"] = {sp: {"n": len(g), "pass": sum(r["pass"] for r in g)}
                     for sp in ("dev", "test") for g in [[r for r in rows if r["split"] == sp]] if g}
    aud = [r for r in rows if r["audit_case"]]
    s["audit_cases"] = {"n": len(aud), "pass": sum(r["pass"] for r in aud)}
    lat = [r["latency_ms"] for r in rows if isinstance(r.get("latency_ms"), int)]
    if lat:
        lat.sort()
        s["latency_ms"] = {"mean": int(statistics.mean(lat)), "p95": lat[min(len(lat) - 1, int(math.ceil(0.95 * len(lat))) - 1)]}
    llm = [r["llm"] for r in rows if r.get("llm")]
    if llm:
        s["llm_calls_per_request"] = round(statistics.mean(x.get("calls") or 0 for x in llm), 2)
        s["tokens"] = {"input": sum(x.get("input_tokens") or 0 for x in llm),
                       "output": sum(x.get("output_tokens") or 0 for x in llm),
                       "thinking": sum(x.get("thinking_tokens") or 0 for x in llm)}
        s["llm_live"] = sorted({str(x.get("live")) for x in llm})
        s["model"] = sorted({str(x.get("model")) for x in llm})
    errs = [e for r in rows for e in r["llm_errors"]]
    s["llm_errors"] = {e: errs.count(e) for e in sorted(set(errs))}
    return s


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=["oracle", "adversarial", "live"], required=True)
    p.add_argument("--split", choices=["all", "dev", "test"], default="all")
    p.add_argument("--task", choices=["all", "inventory", "meal", "guide", "worklog"], default="all")
    p.add_argument("--ids", default="", help="comma-separated scenario ids")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--out", default="", help="write the full JSON result here (e.g. reports/agent-eval-oracle.json)")
    p.add_argument("--sleep", type=float, default=0.0, help="seconds between live scenarios (rate limits)")
    args = p.parse_args(argv)

    data = json.loads(SCEN.read_text(encoding="utf-8"))
    rows = data["scenarios"]
    if args.split != "all":
        rows = [s for s in rows if s["split"] == args.split]
    if args.task != "all":
        rows = [s for s in rows if s["task"] == args.task]
    if args.ids:
        want = set(args.ids.split(","))
        rows = [s for s in rows if s["id"] in want]
    if args.mode == "adversarial":
        rows = [s for s in rows if s.get("trap")]
    if args.limit:
        rows = rows[: args.limit]

    live_factory = None
    if args.mode == "live":
        env_settings = load_settings(api_token=TOKEN)  # .env model/key; the eval token and temp DB replace the rest
        if env_settings.llm_provider != "gemini" or not env_settings.gemini_api_key or not env_settings.llm_model:
            print("BLOCKED: GEMINI_API_KEY REQUIRED (set LLM_PROVIDER=gemini, LLM_MODEL and GEMINI_API_KEY in .env). "
                  "No live result was produced.")
            return 2
        live_factory = factory.build_agent_provider
    work = Path(tempfile.mkdtemp(prefix="agent-eval-tpl-"))
    try:
        template = build_template(work)
        base = load_settings(env_file=None if args.mode == "live" else work / "none.env", api_token=TOKEN,
                             database_path=work / "unused.sqlite3", upload_dir=work / "u",
                             **({} if args.mode == "live" else {"llm_provider": "mock"}))
        ph = placeholders(base.app_timezone)
        results = []
        for i, sc in enumerate(rows):
            res = run_one(sc, args.mode, template, base, live_factory, ph)
            results.append(res)
            flag = "PASS" if res["pass"] else "FAIL"
            print(f"{flag}  {sc['id']:<8} {res['status']:<24} {','.join(res['called']) or '-':<40} {sc['say'][:50]}")
            if args.sleep and args.mode == "live" and i + 1 < len(rows):
                time.sleep(args.sleep)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    summary = summarize(results, args.mode)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"summary": summary, "level": {"oracle": "MOCK (server-side check)",
                                                                "adversarial": "MOCK (server-side guard check)",
                                                                "live": "LIVE API"}[args.mode],
                                   "generated_at": datetime.now().isoformat(timespec="seconds"),
                                   "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if summary["unexpected_db_change"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
