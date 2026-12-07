"""Runtime settings loaded from environment variables (and an optional .env file).

No third-party dotenv dependency: a tiny parser reads KEY=VALUE lines so the
backend runs with the minimal requirements on Windows PowerShell.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path: Path) -> None:
    """Populate os.environ from a .env file without overriding existing values."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else (REPO_ROOT / path)


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    api_token: str
    database_path: Path
    upload_dir: Path
    max_upload_bytes: int = 15 * 1024 * 1024
    meal_retention_days: int = 14
    nutrition_csvs: tuple = field(default_factory=lambda: (REPO_ROOT / "sample-data" / "nutrition_reference_public.csv",
                                                           REPO_ROOT / "sample-data" / "nutrition_demo.csv"))
    mfds_api_key: str = ""
    mfds_base_url: str = "https://apis.data.go.kr/1471000/FoodNtrCpntDbInfo03"
    mfds_operation: str = "getFoodNtrCpntDbInq03"
    ocr_enabled: bool = True
    ocr_lang: str = "eng"
    food_model_plugin: str = "none"
    app_timezone: str = "Asia/Seoul"
    inventory_xlsx_path: Path | None = None
    inventory_xlsx_poll_seconds: float = 30.0
    inventory_xlsx_merge_policy: str = "merge_delta"
    inventory_xlsx_auto_apply: bool = True
    # Task 1 P1-A: optional product-photo Vision candidates (never trusted as an ID; user confirms)
    vision_provider: str = "none"          # none | mock | anthropic
    vision_model: str = "claude-sonnet-5-5"
    vision_api_key: str = ""
    vision_api_url: str = "https://api.anthropic.com/v1/messages"
    vision_timeout_seconds: float = 20.0
    vision_mock_json: str = ""             # provider=mock only: fixed JSON reply (tests / UI demo)
    # Task 1 P1-C
    expiry_warning_days: int = 60
    # Task 2 P0-A: food NAME candidates from an existing multimodal model (server-side fallback; keys stay here)
    food_vision_provider: str = "none"     # none | mock | anthropic | openai_compatible
    food_vision_model: str = "claude-sonnet-5-5"
    food_vision_api_key: str = ""
    food_vision_api_url: str = ""          # anthropic: default Messages URL; openai_compatible: required
    food_vision_timeout_seconds: float = 30.0
    food_vision_mock_json: str = ""        # provider=mock only (tests / UI demo; results are marked DEMO)
    food_vision_image_max_side: int = 768
    # Task 4: field work log
    worklog_author_id: str = "poc-user-1"   # pseudonym; single-user PoC
    worklog_max_photos: int = 3
    worklog_max_photo_bytes: int = 10 * 1024 * 1024
    worklog_photo_retention_days: int = 14
    worklog_draft_ttl_hours: int = 24
    worklog_deleted_keep_days: int = 7
    worklog_is_demo: bool = True            # PoC default: virtual places / equipment only
    worklog_llm_provider: str = "none"      # none | mock | anthropic | openai_compatible
    worklog_llm_model: str = "claude-sonnet-5-5"
    worklog_llm_api_key: str = ""
    worklog_llm_api_url: str = ""
    worklog_llm_timeout_seconds: float = 20.0
    worklog_llm_mock_json: str = ""
    worklog_rules_mark_done: bool = False   # false: only the person marks an action done (pre-merge review)
    worklog_vision_provider: str = "none"   # none | mock | food_vision (WORKLOG-01, explicit request only)
    worklog_vision_mock_json: str = ""
    # Task 3: medical-device user guide RAG
    manuals_dir: Path = Path("private/manuals")   # git-ignored; real manuals live only here
    guide_llm_provider: str = "none"             # none (extractive) | mock | anthropic | openai_compatible
    guide_llm_model: str = "claude-sonnet-5-5"
    guide_llm_api_key: str = ""
    guide_llm_api_url: str = ""
    guide_llm_timeout_seconds: float = 20.0
    guide_llm_mock_json: str = ""
    guide_llm_external_allowed: bool = False     # manual text leaves the server only after company approval
    guide_ocr: bool = False                      # OCR scanned PDFs at import (tesseract); off = 'ocr_required'
    # LLM Agent (Gemini Flash by default; provider-neutral, see backend/app/agent/llm/)
    llm_provider: str = "none"                   # none | gemini | mock (tests only) | ollama (NOT VERIFIED)
    llm_model: str = ""                          # e.g. gemini-3.8-flash - never hard-coded, set in .env
    gemini_api_key: str = ""                     # server .env only; never in aiui-agent/ or the AIX
    llm_timeout_seconds: float = 30.0
    llm_max_tool_rounds: int = 3                 # LLM calls per user turn = rounds (tool results go back at most N-1 times)
    llm_temperature: float | None = None         # None = model default (Gemini 3 docs recommend the default)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = ""
    agent_session_ttl_minutes: int = 30
    agent_confirmation_ttl_seconds: int = 180
    agent_history_turns: int = 6
    agent_max_use_quantity: int = 100            # business rule for one voice/agent stock use
    agent_rules_fallback: str = "readonly"       # readonly (stock lookup only, marked) | off; never writes
    agent_image_max_side: int = 1024


def load_settings(env_file: Path | None = None, **overrides) -> Settings:
    """Build Settings from the environment. ``overrides`` win (used by tests)."""
    _load_dotenv(env_file or (REPO_ROOT / ".env"))
    env = os.environ
    llm_model = env.get("LLM_MODEL", "").strip()
    gemini_key = env.get("GEMINI_API_KEY", "").strip()

    def _prov(name: str) -> str:
        return env.get(name, "none").strip().lower() or "none"

    def _model(name: str, provider: str) -> str:
        # explicit *_MODEL wins; a gemini feature with no own model uses LLM_MODEL; legacy default otherwise
        own = env.get(name, "").strip()
        if provider == "gemini" and (not own or own.startswith("claude-")):  # copied .env.example default
            return llm_model
        return own or "claude-sonnet-5-5"

    def _key(name: str, provider: str, legacy: str = "") -> str:
        return env.get(name, "") or (gemini_key if provider == "gemini" else legacy)

    values = dict(
        api_token=env.get("API_TOKEN", ""),
        database_path=_resolve(env.get("DATABASE_PATH", "data/poc.sqlite3")),
        upload_dir=_resolve(env.get("UPLOAD_DIR", "uploads")),
        max_upload_bytes=int(float(env.get("MAX_UPLOAD_MB", "15")) * 1024 * 1024),
        meal_retention_days=int(env.get("MEAL_RETENTION_DAYS", "14")),
        nutrition_csvs=tuple(_resolve(p.strip()) for p in env.get(
            "NUTRITION_CSV", "sample-data/nutrition_reference_public.csv,sample-data/nutrition_demo.csv").split(",") if p.strip()),
        mfds_api_key=env.get("MFDS_API_KEY", ""),
        mfds_base_url=env.get("MFDS_BASE_URL", "https://apis.data.go.kr/1471000/FoodNtrCpntDbInfo03"),
        mfds_operation=env.get("MFDS_OPERATION", "getFoodNtrCpntDbInq03"),
        ocr_enabled=_bool(env.get("OCR_ENABLED"), True),
        ocr_lang=env.get("OCR_LANG", "eng"),
        food_model_plugin=env.get("FOOD_MODEL_PLUGIN", "none").strip().lower() or "none",
        app_timezone=env.get("APP_TIMEZONE", "Asia/Seoul"),
        inventory_xlsx_path=_resolve(env["INVENTORY_XLSX_PATH"]) if env.get("INVENTORY_XLSX_PATH") else None,
        # unset/empty -> 30 s; "0" only when explicitly configured (= background poller off)
        inventory_xlsx_poll_seconds=float(env.get("INVENTORY_XLSX_POLL_SECONDS", "").strip() or 30),
        inventory_xlsx_merge_policy=env.get("INVENTORY_XLSX_MERGE_POLICY", "merge_delta"),
        inventory_xlsx_auto_apply=_bool(env.get("INVENTORY_XLSX_AUTO_APPLY"), True),
        vision_provider=env.get("VISION_PROVIDER", "none").strip().lower() or "none",
        vision_model=_model("VISION_MODEL", _prov("VISION_PROVIDER")),
        vision_api_key=_key("VISION_API_KEY", _prov("VISION_PROVIDER"), env.get("ANTHROPIC_API_KEY", "")),
        vision_api_url=env.get("VISION_API_URL", "https://api.anthropic.com/v1/messages"),
        vision_timeout_seconds=float(env.get("VISION_TIMEOUT_SECONDS", "20") or 20),
        vision_mock_json=env.get("VISION_MOCK_JSON", ""),
        expiry_warning_days=int(env.get("EXPIRY_WARNING_DAYS", "60") or 60),
        food_vision_provider=env.get("FOOD_VISION_PROVIDER", "none").strip().lower() or "none",
        food_vision_model=_model("FOOD_VISION_MODEL", _prov("FOOD_VISION_PROVIDER")),
        food_vision_api_key=_key("FOOD_VISION_API_KEY", _prov("FOOD_VISION_PROVIDER")),
        food_vision_api_url=env.get("FOOD_VISION_API_URL", ""),
        food_vision_timeout_seconds=float(env.get("FOOD_VISION_TIMEOUT_SECONDS", "30") or 30),
        food_vision_mock_json=env.get("FOOD_VISION_MOCK_JSON", ""),
        food_vision_image_max_side=int(env.get("FOOD_VISION_IMAGE_MAX_SIDE", "768") or 768),
        worklog_author_id=env.get("WORKLOG_AUTHOR_ID", "poc-user-1") or "poc-user-1",
        worklog_max_photos=int(env.get("WORKLOG_MAX_PHOTOS", "3") or 3),
        worklog_max_photo_bytes=int(env.get("WORKLOG_MAX_PHOTO_MB", "10") or 10) * 1024 * 1024,
        worklog_photo_retention_days=int(env.get("WORKLOG_PHOTO_RETENTION_DAYS", "14") or 14),
        worklog_draft_ttl_hours=int(env.get("WORKLOG_DRAFT_TTL_HOURS", "24") or 24),
        worklog_deleted_keep_days=int(env.get("WORKLOG_DELETED_KEEP_DAYS", "7") or 7),
        worklog_is_demo=env.get("WORKLOG_IS_DEMO", "true").strip().lower() not in ("0", "false", "no"),
        worklog_llm_provider=env.get("WORKLOG_LLM_PROVIDER", "none").strip().lower() or "none",
        worklog_llm_model=_model("WORKLOG_LLM_MODEL", _prov("WORKLOG_LLM_PROVIDER")),
        worklog_llm_api_key=_key("WORKLOG_LLM_API_KEY", _prov("WORKLOG_LLM_PROVIDER")),
        worklog_llm_api_url=env.get("WORKLOG_LLM_API_URL", ""),
        worklog_llm_timeout_seconds=float(env.get("WORKLOG_LLM_TIMEOUT_SECONDS", "20") or 20),
        worklog_llm_mock_json=env.get("WORKLOG_LLM_MOCK_JSON", ""),
        worklog_rules_mark_done=env.get("WORKLOG_RULES_MARK_DONE", "false").strip().lower() in ("1", "true", "yes", "on"),
        worklog_vision_provider=env.get("WORKLOG_VISION_PROVIDER", "none").strip().lower() or "none",
        worklog_vision_mock_json=env.get("WORKLOG_VISION_MOCK_JSON", ""),
        manuals_dir=_resolve(env.get("MANUALS_DIR", "private/manuals")),
        guide_llm_provider=env.get("GUIDE_LLM_PROVIDER", "none").strip().lower() or "none",
        guide_llm_model=_model("GUIDE_LLM_MODEL", _prov("GUIDE_LLM_PROVIDER")),
        guide_llm_api_key=_key("GUIDE_LLM_API_KEY", _prov("GUIDE_LLM_PROVIDER")),
        guide_llm_api_url=env.get("GUIDE_LLM_API_URL", ""),
        guide_llm_timeout_seconds=float(env.get("GUIDE_LLM_TIMEOUT_SECONDS", "20") or 20),
        guide_llm_mock_json=env.get("GUIDE_LLM_MOCK_JSON", ""),
        guide_llm_external_allowed=env.get("GUIDE_LLM_EXTERNAL_ALLOWED", "false").strip().lower() in ("1", "true", "yes"),
        guide_ocr=env.get("GUIDE_OCR", "false").strip().lower() in ("1", "true", "yes"),
        llm_provider=_prov("LLM_PROVIDER"),
        llm_model=llm_model,
        gemini_api_key=gemini_key,
        llm_timeout_seconds=float(env.get("LLM_TIMEOUT_SECONDS", "30") or 30),
        llm_max_tool_rounds=int(env.get("LLM_MAX_TOOL_ROUNDS", "3") or 3),
        llm_temperature=float(env["LLM_TEMPERATURE"]) if env.get("LLM_TEMPERATURE", "").strip() else None,
        ollama_base_url=env.get("OLLAMA_BASE_URL", "http://localhost:11434").strip() or "http://localhost:11434",
        ollama_model=env.get("OLLAMA_MODEL", "").strip(),
        agent_session_ttl_minutes=int(env.get("AGENT_SESSION_TTL_MINUTES", "30") or 30),
        agent_confirmation_ttl_seconds=int(env.get("AGENT_CONFIRMATION_TTL_SECONDS", "180") or 180),
        agent_history_turns=int(env.get("AGENT_HISTORY_TURNS", "6") or 6),
        agent_max_use_quantity=int(env.get("AGENT_MAX_USE_QUANTITY", "100") or 100),
        agent_rules_fallback=env.get("AGENT_RULES_FALLBACK", "readonly").strip().lower() or "readonly",
        agent_image_max_side=int(env.get("AGENT_IMAGE_MAX_SIDE", "1024") or 1024),
    )
    values.update(overrides)
    for key in ("database_path", "upload_dir"):
        if isinstance(values[key], str):
            values[key] = _resolve(values[key])
    if isinstance(values.get("inventory_xlsx_path"), str):
        values["inventory_xlsx_path"] = _resolve(values["inventory_xlsx_path"])
    if float(values["inventory_xlsx_poll_seconds"]) < 0:
        raise RuntimeError("INVENTORY_XLSX_POLL_SECONDS must be >= 0 (0 = explicitly off)")
    if values["inventory_xlsx_merge_policy"] not in ("merge_delta", "db_wins", "excel_wins"):
        raise RuntimeError("INVENTORY_XLSX_MERGE_POLICY must be merge_delta | db_wins | excel_wins")
    if values["vision_provider"] not in ("none", "mock", "anthropic", "gemini"):
        raise RuntimeError("VISION_PROVIDER must be none | mock | anthropic | gemini")
    if values["food_vision_provider"] not in ("none", "mock", "anthropic", "openai_compatible", "gemini"):
        raise RuntimeError("FOOD_VISION_PROVIDER must be none | mock | anthropic | openai_compatible | gemini")
    if values["food_vision_provider"] == "openai_compatible" and not values["food_vision_api_url"]:
        raise RuntimeError("FOOD_VISION_API_URL is required for FOOD_VISION_PROVIDER=openai_compatible")
    if values["worklog_llm_provider"] not in ("none", "mock", "anthropic", "openai_compatible", "gemini"):
        raise RuntimeError("WORKLOG_LLM_PROVIDER must be none | mock | anthropic | openai_compatible | gemini")
    if values["worklog_llm_provider"] == "openai_compatible" and not values["worklog_llm_api_url"]:
        raise RuntimeError("WORKLOG_LLM_API_URL is required for WORKLOG_LLM_PROVIDER=openai_compatible")
    if values["worklog_vision_provider"] not in ("none", "mock", "food_vision"):
        raise RuntimeError("WORKLOG_VISION_PROVIDER must be none | mock | food_vision")
    if values["guide_llm_provider"] not in ("none", "mock", "anthropic", "openai_compatible", "gemini"):
        raise RuntimeError("GUIDE_LLM_PROVIDER must be none | mock | anthropic | openai_compatible | gemini")
    if values["llm_provider"] not in ("none", "gemini", "mock", "ollama"):
        raise RuntimeError("LLM_PROVIDER must be none | gemini | mock | ollama")
    if values["agent_rules_fallback"] not in ("readonly", "off"):
        raise RuntimeError("AGENT_RULES_FALLBACK must be readonly | off")
    if not 1 <= int(values["llm_max_tool_rounds"]) <= 6:
        raise RuntimeError("LLM_MAX_TOOL_ROUNDS must be 1..6")
    if values["guide_llm_provider"] == "openai_compatible" and not values["guide_llm_api_url"]:
        raise RuntimeError("GUIDE_LLM_API_URL is required for GUIDE_LLM_PROVIDER=openai_compatible")
    if not 1 <= int(values["worklog_max_photos"]) <= 10:
        raise RuntimeError("WORKLOG_MAX_PHOTOS must be 1..10")
    if not 256 <= int(values["food_vision_image_max_side"]) <= 2048:
        raise RuntimeError("FOOD_VISION_IMAGE_MAX_SIDE must be 256..2048")
    values["nutrition_csvs"] = tuple(_resolve(p) if isinstance(p, str) else p for p in values["nutrition_csvs"])
    settings = Settings(**values)
    if not settings.api_token:
        raise RuntimeError(
            "API_TOKEN is not set. Copy .env.example to .env and set a long random API_TOKEN; "
            "write APIs are never served without authentication."
        )
    return settings
