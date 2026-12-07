"""Optional AI tidy-up of a work-log draft (Task 4, stage 2). The rules draft (worklog_parser) is always made first;
this only rephrases/regroups it, and every AI item must be GROUNDED in the transcript or it is dropped.

What is AI here: only the wording/grouping of observations, actions and follow-ups (and the summary) when
WORKLOG_LLM_PROVIDER is set (server) or the glasses send their LanguageModel reply (mode=device_llm).
What is never taken from the model: place, assignee, date, photos, numbers that were not said, and a 'completed'
label for something the transcript says is needed/planned. On any failure the rules draft is returned unchanged.
Real providers are NOT VERIFIED in this PoC (no key / network here).
"""
from __future__ import annotations

import json
import re
import socket
import sqlite3
import urllib.error
import urllib.request
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import worklog_parser as wp
from .food_vision import _extract_json

LISTS = ("observations", "actions_completed", "follow_up_actions", "actions_unclear")

SYSTEM = (
    "You tidy up a short field work note for a medical-device demo team. Use ONLY facts in the transcript. "
    "Never add numbers, places, people, device states, defects or completion that are not in the transcript. "
    "If a clause says something is needed, planned, requested or for tomorrow, it is a follow-up action, NOT completed. "
    "If it is unclear whether an action was done, put it in actions_unclear. Each list item is a short phrase that "
    "keeps the transcript's words. Reply with JSON only: "
    '{"work_type": "...", "product_candidates": [], "observations": [], "actions_completed": [], '
    '"follow_up_actions": [], "actions_unclear": [], "summary": "<= 2 sentences, Korean"}'
)


class LlmDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    work_type: Optional[str] = Field(default=None, max_length=60)
    product_candidates: list[str] = Field(default_factory=list, max_length=10)
    observations: list[str] = Field(default_factory=list, max_length=20)
    actions_completed: list[str] = Field(default_factory=list, max_length=20)
    follow_up_actions: list[str] = Field(default_factory=list, max_length=20)
    actions_unclear: list[str] = Field(default_factory=list, max_length=20)
    summary: Optional[str] = Field(default=None, max_length=600)


def status(settings) -> dict[str, Any]:
    p = settings.worklog_llm_provider
    if p == "none":
        return {"provider": "none", "available": False, "reason": "WORKLOG_LLM_PROVIDER=none (rules only)"}
    if p == "mock":
        return {"provider": "mock", "available": True, "is_demo": True, "reason": "fixed WORKLOG_LLM_MOCK_JSON (DEMO)"}
    if not settings.worklog_llm_api_key:
        return {"provider": p, "available": False, "reason": "WORKLOG_LLM_API_KEY not set"}
    return {"provider": p, "available": True, "model": settings.worklog_llm_model, "reason": "configured (NOT VERIFIED)"}


def user_prompt(transcript: str, base: dict[str, Any]) -> str:
    ref = {k: base[k] for k in ("work_type", "product_candidates", *LISTS)}
    return ("Transcript:\n" + transcript[:2000] + "\n\nRule-based draft (may be imperfect):\n"
            + json.dumps(ref, ensure_ascii=False))


def _post(url, body, headers, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - configured URL
        return json.loads(resp.read().decode("utf-8"))


def call_provider(settings, transcript: str, base: dict[str, Any]) -> tuple[str, str | None]:
    """-> (status, text). status: ok | timeout | provider_error | model_unavailable | disabled."""
    st = status(settings)
    if not st["available"]:
        return "disabled", None
    if settings.worklog_llm_provider == "mock":
        return "ok", settings.worklog_llm_mock_json or "{}"
    prompt = user_prompt(transcript, base)
    if settings.worklog_llm_provider == "gemini":  # reply is grounded by ground() exactly like other providers
        from ..agent.llm.feature_calls import gemini_text

        st_, text_ = gemini_text("worklog", settings, api_key=settings.worklog_llm_api_key,
                                 model=settings.worklog_llm_model, timeout=settings.worklog_llm_timeout_seconds,
                                 system=SYSTEM, user=prompt)
        if st_ == "ok":
            return "ok", text_
        return ("model_unavailable" if st_ in ("auth_failed", "model_unavailable", "not_configured")
                else "timeout" if st_ == "timeout" else "provider_error"), None
    try:
        if settings.worklog_llm_provider == "anthropic":
            out = _post(settings.worklog_llm_api_url or "https://api.anthropic.com/v1/messages",
                        {"model": settings.worklog_llm_model, "max_tokens": 700, "system": SYSTEM,
                         "messages": [{"role": "user", "content": prompt}]},
                        {"x-api-key": settings.worklog_llm_api_key, "anthropic-version": "2023-06-01"},
                        settings.worklog_llm_timeout_seconds)
            return "ok", "".join(p.get("text", "") for p in out.get("content", []) if p.get("type") == "text")
        out = _post(settings.worklog_llm_api_url, {"model": settings.worklog_llm_model, "max_tokens": 700, "messages": [
            {"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]},
            {"authorization": "Bearer " + settings.worklog_llm_api_key}, settings.worklog_llm_timeout_seconds)
        return "ok", str(((out.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    except urllib.error.HTTPError as exc:
        return ("model_unavailable" if exc.code in (401, 403, 404) else "provider_error"), None
    except (TimeoutError, socket.timeout):
        return "timeout", None
    except urllib.error.URLError as exc:
        return ("timeout" if "timed out" in str(exc.reason) else "provider_error"), None
    except (OSError, ValueError):
        return "provider_error", None


# ------------------------------------------------------------------ grounding
def _norm(s: str) -> str:
    return re.sub(r"\s+", "", wp.normalize_numbers(s or "")).lower()


def _tokens(s: str) -> list[str]:
    return [t for t in re.split(r"[\s,.;:!?()\[\]]+", wp.normalize_numbers(s or "").lower()) if len(t) >= 2]


def _tok_in(t: str, tn: str) -> bool:
    """token (or its stem without up to 3 trailing syllables, e.g. particles/endings) occurs in the transcript"""
    if t in tn:
        return True
    return any(t[:k] in tn for k in range(len(t) - 1, max(1, len(t) - 4), -1) if k >= 2)


def grounded(item: str, transcript_norm: str, allowed_numbers: set[str]) -> bool:
    """An AI item is kept only if every number in it was said and >= 70 % of its words occur in the transcript."""
    if not set(re.findall(r"\d+", wp.normalize_numbers(item))) <= allowed_numbers:
        return False
    toks = _tokens(item)
    if not toks:
        return False
    return sum(1 for t in toks if _tok_in(t, transcript_norm)) / len(toks) >= 0.7


def _completion_in_transcript(item: str, clauses: list[str]) -> str:
    """How the transcript itself describes the action in an AI 'completed' item: follow_up | completed | unclear.
    Looks at the clauses that mention the same action word (교체, 보충, ...); needed/planned wins over done."""
    stems = [a for a in wp.ACTION_STEMS if a in item]
    related = [c for c in clauses if any(a in c for a in stems)] if stems else []
    kinds = {wp.classify(c) for c in related}
    if "follow_up" in kinds:
        return "follow_up"
    if "completed" in kinds:
        return "completed"
    return "unclear"


def ground(draft: LlmDraft, transcript: str, base: dict[str, Any], user_products: str | None) -> tuple[dict, list[str]]:
    tn = _norm(transcript)
    allowed = set(re.findall(r"\d+", wp.normalize_numbers(transcript)))
    clauses = wp._split(wp.normalize_numbers(transcript))
    warnings: list[str] = []
    out: dict[str, list[str]] = {k: [] for k in LISTS}
    for key in LISTS:
        for item in getattr(draft, key):
            item = str(item).strip()[:200]
            if not item:
                continue
            if not grounded(item, tn, allowed):
                warnings.append(f"ungrounded_item_dropped:{key}:{item[:40]}")
                continue
            target = key
            if key == "actions_completed":
                kind = _completion_in_transcript(item, clauses)
                if kind == "follow_up":
                    target = "follow_up_actions"
                    warnings.append(f"completed_but_transcript_says_needed->follow_up:{item[:40]}")
                elif kind != "completed":
                    target = "actions_unclear"
                    warnings.append(f"completion_not_stated->unclear:{item[:40]}")
            if item not in out[target]:
                out[target].append(item)
    products = []
    for pname in draft.product_candidates:
        if _norm(pname) and (_norm(pname) in tn or _norm(pname) in _norm(user_products or "")):
            products.append(pname[:60])
        else:
            warnings.append(f"ungrounded_product_dropped:{pname[:40]}")
    summary = (draft.summary or "").strip()
    if summary and not set(re.findall(r"\d+", wp.normalize_numbers(summary))) <= allowed:
        warnings.append("summary_has_unsaid_number -> rules summary kept")
        summary = ""
    res = {**out, "product_candidates": products or base["product_candidates"], "summary": summary or base["summary"]}
    if draft.work_type and draft.work_type.strip():
        res["work_type"] = draft.work_type.strip()[:60]
    return res, warnings


def _status(r: dict[str, Any]) -> str:
    problem = any(wp.PROBLEM_RE.search(o) or wp.NOT_DONE.search(o) or wp.NOT_DONE_2.search(o) or wp.NOT_RIGHT.search(o)
                  for o in r["observations"])
    if r["follow_up_actions"] or r["actions_unclear"] or problem:
        return "확인 필요"
    if r["actions_completed"]:
        return "조치 완료"
    if r["observations"] and all(wp.NORMAL_RE.search(o) for o in r["observations"]):
        return "정상"
    return "기록"


def refine(conn: sqlite3.Connection, settings, base: dict[str, Any], transcript: str, *, mode: str,
           llm_text: str | None, user_fields: dict[str, Any]) -> dict[str, Any]:
    if mode == "device_llm":
        st, text, source = ("ok", llm_text, "device_llm") if llm_text else ("disabled", None, "device_llm")
    elif mode == "agent_llm":  # JSON produced by the server agent's provider (agent/tools/worklog.py); same grounding
        st, text, source = ("ok", llm_text, f"agent_llm:{settings.llm_provider}") if llm_text else ("disabled", None, "agent_llm")
    else:
        st, text = call_provider(settings, transcript, base)
        source = f"llm:{settings.worklog_llm_provider}"
    fallback = {**base, "warnings": list(base["warnings"])}
    if st != "ok" or not text:
        fallback["warnings"].append(f"ai_not_used:{st} - rules draft shown")
        return fallback
    try:
        data = _extract_json(text)
        draft = LlmDraft.model_validate(data if isinstance(data, dict) else {})
    except (ValueError, ValidationError):
        fallback["warnings"].append("ai_reply_invalid_json - rules draft shown")
        return fallback
    g, warnings = ground(draft, transcript, base, user_fields.get("products"))
    if not any(g[k] for k in LISTS):
        fallback["warnings"].append("ai_reply_had_no_grounded_items - rules draft shown")
        fallback["warnings"].extend(warnings)
        return fallback
    res = {**base, **g, "structure_source": source, "warnings": list(base["warnings"]) + warnings,
           "is_demo": bool(base["is_demo"] or (settings.worklog_llm_provider == "mock" and mode not in ("device_llm", "agent_llm"))
                          or (mode == "agent_llm" and settings.llm_provider == "mock"))}
    if not settings.worklog_rules_mark_done and res["actions_completed"]:  # same rule as the parser: the person decides
        res["actions_unclear"] = list(res["actions_unclear"]) + [x for x in res["actions_completed"]
                                                                 if x not in res["actions_unclear"]]
        res["actions_completed"] = []
    res["status"] = _status(res)
    unc = [u for u in base["uncertain_fields"] if u != "조치 완료 여부"]
    if res["actions_unclear"]:
        unc.append("조치 완료 여부")
    res["uncertain_fields"] = unc
    if res["summary"] != base["summary"]:
        # round 6: the AI summary is free text ('… 모두 완료함' for '센서 교체 안 했음'); the record's summary is the
        # template of its own lists, so it cannot claim more than the lists say
        warnings_ = res["warnings"] + ["ai_summary_replaced_by_list_summary"]
        res = {**wp.derive(res), "warnings": warnings_, "status": res["status"]}
    return res
