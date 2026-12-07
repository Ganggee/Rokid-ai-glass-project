"""SQLite schema (sqlite3, no ORM). SQLite is the operational source of truth;
Excel/CSV is only an import/export format.

Schema changes are additive: each statement is idempotent so `init_db` can run
on every start without losing data.
"""

SCHEMA_VERSION = 8  # v8: agent_sessions / agent_confirmations / agent_turns (additive)

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ---------------------------------------------------------------- inventory
CREATE TABLE IF NOT EXISTS products (
    product_id      TEXT PRIMARY KEY,
    product_name    TEXT NOT NULL,
    category        TEXT,
    stock_qty       INTEGER NOT NULL CHECK (stock_qty >= 0),
    unit            TEXT NOT NULL DEFAULT 'ea',
    barcode         TEXT,
    qr_value        TEXT,
    lot_no          TEXT,
    expiration_date TEXT,
    location        TEXT,
    aliases         TEXT,
    is_demo         INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

-- QR / barcode -> product mapping (one product may carry several codes)
CREATE TABLE IF NOT EXISTS product_codes (
    code_type  TEXT NOT NULL CHECK (code_type IN ('qr', 'barcode')),
    code_value TEXT NOT NULL,
    product_id TEXT NOT NULL REFERENCES products(product_id) ON DELETE CASCADE,
    PRIMARY KEY (code_type, code_value)
);

-- Append-only stock history. Every stock change writes exactly one row.
CREATE TABLE IF NOT EXISTS inventory_transactions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id        TEXT NOT NULL REFERENCES products(product_id),
    tx_type           TEXT NOT NULL CHECK (tx_type IN ('seed', 'use', 'adjust')),
    quantity_delta    INTEGER NOT NULL,
    stock_before      INTEGER NOT NULL,
    stock_after       INTEGER NOT NULL CHECK (stock_after >= 0),
    idempotency_key   TEXT UNIQUE,
    source            TEXT NOT NULL,
    client_timestamp  TEXT,
    import_batch_id   TEXT,
    note              TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tx_product ON inventory_transactions(product_id, id);

CREATE TABLE IF NOT EXISTS import_batches (
    id           TEXT PRIMARY KEY,
    filename     TEXT NOT NULL,
    file_sha256  TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('previewed', 'committed')),
    preview_json TEXT NOT NULL,
    report_json  TEXT,
    created_at   TEXT NOT NULL,
    committed_at TEXT
);

-- Recognition outcomes so QR/barcode vs OCR success can be reported separately
CREATE TABLE IF NOT EXISTS recognition_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,       -- qr | barcode | ocr | code_lookup
    outcome    TEXT NOT NULL,       -- matched | candidates | none | error | unavailable
    created_at TEXT NOT NULL
);

-- ---------------------------------------------------------------- meals
CREATE TABLE IF NOT EXISTS meal_sessions (
    id         TEXT PRIMARY KEY,
    status     TEXT NOT NULL,       -- created | before_captured | after_captured | analyzed
    note       TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meal_images (
    id         TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES meal_sessions(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL CHECK (kind IN ('before', 'after')),
    file_path  TEXT NOT NULL,
    mime_type  TEXT NOT NULL,
    width      INTEGER NOT NULL,
    height     INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256     TEXT NOT NULL,
    detected_regions TEXT,      -- JSON candidate regions (before photo only)
    created_at TEXT NOT NULL,
    UNIQUE (session_id, kind)
);

CREATE TABLE IF NOT EXISTS nutrition_references (
    id                  TEXT PRIMARY KEY,
    food_name           TEXT NOT NULL,
    aliases             TEXT,
    kcal_per_100g       REAL,
    carbs_g_per_100g    REAL,
    protein_g_per_100g  REAL,
    fat_g_per_100g      REAL,
    source              TEXT NOT NULL,
    source_detail       TEXT,
    is_demo             INTEGER NOT NULL DEFAULT 1,
    updated_at          TEXT NOT NULL
);
-- iteration 2 columns are added by db.migrate() (PRAGMA table_info based, idempotent)

CREATE TABLE IF NOT EXISTS meal_items (
    id                    TEXT PRIMARY KEY,
    session_id            TEXT NOT NULL REFERENCES meal_sessions(id) ON DELETE CASCADE,
    position              INTEGER NOT NULL,
    label                 TEXT NOT NULL,
    nutrition_ref_id      TEXT REFERENCES nutrition_references(id),
    initial_serving_grams REAL,
    serving_source        TEXT,     -- user | demo_assumption | NULL
    before_region         TEXT,     -- JSON {"type":"bbox"|"polygon", ...} in before-image pixels
    after_region          TEXT,     -- JSON, optional manual region in after-image pixels
    created_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meal_analyses (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES meal_sessions(id) ON DELETE CASCADE,
    analysis_method TEXT NOT NULL,
    is_demo         INTEGER NOT NULL,
    result_json     TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

-- ---------------------------------------------------------------- meal diary (iteration 2)
CREATE TABLE IF NOT EXISTS meal_logs (
    id              TEXT PRIMARY KEY,
    log_date        TEXT NOT NULL,          -- YYYY-MM-DD, fixed at parse time (APP_TIMEZONE)
    meal_type       TEXT NOT NULL CHECK (meal_type IN ('breakfast', 'lunch', 'dinner', 'snack')),
    source          TEXT NOT NULL CHECK (source IN ('voice', 'analysis', 'manual')),
    meal_session_id TEXT,
    analysis_id     TEXT UNIQUE,            -- one log per analysis (from-session idempotency)
    idempotency_key TEXT UNIQUE,
    utterance       TEXT,
    note            TEXT,
    created_at      TEXT NOT NULL,
    deleted_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_meal_logs_date ON meal_logs(log_date, meal_type);

-- Values are SNAPSHOTS at logging time: later reference updates never change history.
CREATE TABLE IF NOT EXISTS meal_log_items (
    id                 TEXT PRIMARY KEY,
    log_id             TEXT NOT NULL REFERENCES meal_logs(id) ON DELETE CASCADE,
    position           INTEGER NOT NULL,
    food_name          TEXT NOT NULL,
    spoken_text        TEXT,
    nutrition_ref_id   TEXT,
    ref_source         TEXT,
    ref_verification   TEXT,
    ref_is_demo        INTEGER NOT NULL DEFAULT 0,
    quantity           REAL,
    unit               TEXT,
    grams              REAL,
    grams_basis        TEXT NOT NULL CHECK (grams_basis IN ('stated', 'serving_size', 'analysis', 'unknown')),
    volume_ml          REAL,               -- 1인분 volume for 100 mL-basis foods (never converted to g)
    kcal_per_100g      REAL,
    carbs_g_per_100g   REAL,
    protein_g_per_100g REAL,
    fat_g_per_100g     REAL,
    kcal               REAL,
    carbs_g            REAL,
    protein_g          REAL,
    fat_g              REAL,
    null_reason        TEXT,
    is_estimate        INTEGER NOT NULL DEFAULT 1
);

-- ---------------------------------------------------------------- inventory <-> Excel (iteration 2)
-- key/value state: change_seq (bumped by triggers on every product/stock change), exported_seq, ...
CREATE TABLE IF NOT EXISTS excel_sync_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT OR IGNORE INTO excel_sync_state(key, value) VALUES ('change_seq', '0');
INSERT OR IGNORE INTO excel_sync_state(key, value) VALUES ('exported_seq', '0');

-- One row per SUCCESSFUL export (a 'writing' row exists only between temp-file write and replace).
-- The snapshot (deduplicated by content hash) is the merge BASELINE for files carrying this export_id.
-- Retention: newest KEEP_EXPORTS (50) + the export_id currently written in the file.
CREATE TABLE IF NOT EXISTS excel_snapshots (
    sha           TEXT PRIMARY KEY,
    snapshot_json TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS excel_exports (
    export_id     TEXT PRIMARY KEY,
    path          TEXT NOT NULL,
    change_seq    INTEGER NOT NULL,
    snapshot_sha  TEXT NOT NULL REFERENCES excel_snapshots(sha),
    sha256        TEXT,
    status        TEXT NOT NULL CHECK (status IN ('writing', 'written')),
    created_at    TEXT NOT NULL
);

-- Every applied external edit (file content) — never applied twice (file_sha UNIQUE).
CREATE TABLE IF NOT EXISTS excel_imports (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    export_id           TEXT NOT NULL,
    file_sha256         TEXT NOT NULL UNIQUE,
    excel_snapshot_json TEXT NOT NULL,
    result_json         TEXT NOT NULL,
    applied_at          TEXT NOT NULL
);

-- conflicts / warnings / applied changes for status and audit
CREATE TABLE IF NOT EXISTS excel_sync_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    kind       TEXT NOT NULL,
    product_id TEXT,
    detail     TEXT
);

CREATE TRIGGER IF NOT EXISTS trg_products_insert_seq AFTER INSERT ON products BEGIN
    UPDATE excel_sync_state SET value = CAST(value AS INTEGER) + 1 WHERE key = 'change_seq';
END;
CREATE TRIGGER IF NOT EXISTS trg_products_update_seq AFTER UPDATE ON products BEGIN
    UPDATE excel_sync_state SET value = CAST(value AS INTEGER) + 1 WHERE key = 'change_seq';
END;

-- ---------------------------------------------------------------- ops
-- Request log without bodies, tokens or photo content.
CREATE TABLE IF NOT EXISTS api_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    method      TEXT NOT NULL,
    path        TEXT NOT NULL,
    status      INTEGER NOT NULL,
    duration_ms REAL NOT NULL,
    error_code  TEXT
);

-- Task 1 (v3): evidence log for on-device checks (connection / camera / speech / keys / display).
-- Never stores photo bytes; speech text is truncated. Used to prove what the RV101 actually did.
CREATE TABLE IF NOT EXISTS device_reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    kind        TEXT NOT NULL,       -- connection | camera | speech | keys | display | note
    outcome     TEXT NOT NULL,       -- ok | fail | partial
    client      TEXT,                -- e.g. aiui-agent 0.2.0 / simulator / rv101 (self-declared)
    detail_json TEXT NOT NULL
);

-- Task 2 (v4): food-name recognition attempts for a meal session (no image bytes; model text excerpt only).
-- Deleted with the session. Items keep their own copy of the confirmed label (meal_items.recognition_source).
CREATE TABLE IF NOT EXISTS meal_recognitions (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES meal_sessions(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,       -- on_device_vlm | external_vlm | demo
    provider    TEXT,
    status      TEXT NOT NULL,       -- ok | no_food | invalid_json | refused | image_unsupported | ...
    latency_ms  INTEGER,
    result_json TEXT NOT NULL,
    raw_excerpt TEXT,                -- first 1000 chars of the model reply (debugging; no image)
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_meal_recognitions_session ON meal_recognitions(session_id, created_at);

-- Task 4 (v5): field voice & photo work log. Separate tables and photo folder (UPLOAD_DIR/worklogs/) from meals.
-- status: draft (not a record yet; expires) -> confirmed (the record) -> deleted (hidden, purged later).
CREATE TABLE IF NOT EXISTS worklogs (
    id                   TEXT PRIMARY KEY,
    status               TEXT NOT NULL CHECK (status IN ('draft', 'confirmed', 'deleted')),
    version              INTEGER NOT NULL DEFAULT 0,
    client_draft_id      TEXT UNIQUE,         -- create idempotency (retry after a lost response)
    author_id            TEXT NOT NULL,       -- pseudonymous PoC user id, not a name
    work_date            TEXT NOT NULL,       -- YYYY-MM-DD (Asia/Seoul by default)
    work_date_source     TEXT NOT NULL,       -- server_default | user | transcript
    timezone             TEXT NOT NULL,
    location_text        TEXT,
    assignee_text        TEXT,
    products_text        TEXT,
    raw_transcript       TEXT,                -- exactly what STT / the person typed first
    edited_transcript    TEXT,                -- after the person's corrections
    transcription_method TEXT,                -- device_stt | typed_hud | typed_admin
    preview_json         TEXT,                -- last structure preview (draft recovery), not the record
    structured_json      TEXT,                -- confirmed content
    structure_source     TEXT,                -- rules | llm:<provider> | device_llm | user_edited
    work_type            TEXT,
    products_json        TEXT,
    confirm_key          TEXT UNIQUE,         -- confirm idempotency
    confirm_fingerprint  TEXT,
    is_demo              INTEGER NOT NULL DEFAULT 1,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    confirmed_at         TEXT,
    deleted_at           TEXT,
    draft_expires_at     TEXT
);
CREATE INDEX IF NOT EXISTS ix_worklogs_status_date ON worklogs(status, work_date);

CREATE TABLE IF NOT EXISTS worklog_photos (
    id          TEXT PRIMARY KEY,
    worklog_id  TEXT NOT NULL REFERENCES worklogs(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    file_path   TEXT,                         -- NULL after retention purge (metadata kept)
    mime_type   TEXT NOT NULL,
    width       INTEGER NOT NULL,
    height      INTEGER NOT NULL,
    size_bytes  INTEGER NOT NULL,
    raw_sha256  TEXT NOT NULL,                -- duplicate check on the uploaded bytes
    sha256      TEXT NOT NULL,                -- stored (re-encoded, metadata-free) file
    source      TEXT NOT NULL,                -- glasses | admin
    captured_at TEXT,                         -- client clock, as sent; never guessed from upload time
    uploaded_at TEXT NOT NULL,
    privacy_flag TEXT,                        -- user_flagged when the person marked it sensitive
    purged_at   TEXT,
    UNIQUE (worklog_id, raw_sha256)
);

-- Append-only change history (confirm / patch / photo removal / delete)
CREATE TABLE IF NOT EXISTS worklog_revisions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    worklog_id  TEXT NOT NULL REFERENCES worklogs(id) ON DELETE CASCADE,
    version     INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    changed_at  TEXT NOT NULL,
    before_json TEXT,
    after_json  TEXT,
    note        TEXT
);

-- Task 3 (v6): medical-device user-guide RAG. Only registered manuals are answer sources.
CREATE TABLE IF NOT EXISTS manual_documents (
    id              TEXT PRIMARY KEY,
    product_id      TEXT NOT NULL,
    model           TEXT NOT NULL,
    manual_title    TEXT NOT NULL,
    manual_version  TEXT NOT NULL,
    revision_date   TEXT,
    language        TEXT,
    source_kind     TEXT NOT NULL,        -- pdf | text | demo_fixture
    source_filename TEXT NOT NULL,        -- file name only (no private path)
    sha256          TEXT NOT NULL UNIQUE, -- same file twice -> one document
    approval_status TEXT NOT NULL CHECK (approval_status IN ('approved', 'pending', 'rejected', 'demo')),
    is_demo         INTEGER NOT NULL DEFAULT 0,
    active          INTEGER NOT NULL DEFAULT 0, -- one active version per (product, model, title)
    superseded_by   TEXT,
    status          TEXT NOT NULL,        -- indexed | ocr_required | no_text | failed
    text_source     TEXT,                 -- text | ocr
    page_count      INTEGER NOT NULL DEFAULT 0,
    text_page_count INTEGER NOT NULL DEFAULT 0,
    missing_pages   TEXT,                 -- JSON list of pages without text
    chunk_count     INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    indexed_at      TEXT,
    deactivated_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_manual_documents_product ON manual_documents(product_id, model, active);

CREATE TABLE IF NOT EXISTS manual_chunks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id       TEXT NOT NULL REFERENCES manual_documents(id) ON DELETE CASCADE,
    chunk_index       INTEGER NOT NULL,
    page_start        INTEGER NOT NULL,
    page_end          INTEGER NOT NULL,
    section           TEXT,
    content           TEXT NOT NULL,
    quarantined       INTEGER NOT NULL DEFAULT 0, -- instruction-like text: never used for answers
    quarantine_reason TEXT
);
CREATE INDEX IF NOT EXISTS ix_manual_chunks_doc ON manual_chunks(document_id, chunk_index);

CREATE TABLE IF NOT EXISTS manual_ingest_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    at              TEXT NOT NULL,
    document_id     TEXT,
    source_filename TEXT,
    sha256          TEXT,
    event           TEXT NOT NULL,
    detail_json     TEXT
);

-- answer trace: no question text (it may contain patient details), only its hash and the sources used
CREATE TABLE IF NOT EXISTS guide_queries (
    request_id      TEXT PRIMARY KEY,
    at              TEXT NOT NULL,
    product_id      TEXT,
    model           TEXT,
    question_sha256 TEXT NOT NULL,
    question_len    INTEGER NOT NULL,
    answerable      INTEGER NOT NULL,
    reason          TEXT,
    mode            TEXT NOT NULL,
    model_used      TEXT,
    citations_json  TEXT,
    latency_ms      INTEGER
);

-- v8 LLM Agent. Session context expires (AGENT_SESSION_TTL_MINUTES) and is deleted on the next access after that.
CREATE TABLE IF NOT EXISTS agent_sessions (
    session_id      TEXT PRIMARY KEY,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    domain          TEXT,
    state_json      TEXT NOT NULL DEFAULT '{}',
    history_json    TEXT NOT NULL DEFAULT '[]'
);

-- every data change the agent proposes; executed at most once (status transition + business idempotency key)
CREATE TABLE IF NOT EXISTS agent_confirmations (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    action          TEXT NOT NULL,
    payload_json    TEXT NOT NULL,
    summary         TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('pending','executing','executed','failed','cancelled','expired','superseded')),
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    decided_at      TEXT,
    result_json     TEXT,
    error_code      TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_conf_session ON agent_confirmations(session_id, status);

-- evaluation / operations log: no utterance text, no image, no key (lengths, tools, codes, latency, tokens only)
CREATE TABLE IF NOT EXISTS agent_turns (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      TEXT NOT NULL UNIQUE,
    session_id      TEXT NOT NULL,
    kind            TEXT NOT NULL,
    at              TEXT NOT NULL,
    input_type      TEXT,
    input_chars     INTEGER,
    status          TEXT,
    error_code      TEXT,
    provider        TEXT,
    model           TEXT,
    llm_live        INTEGER,
    llm_calls       INTEGER NOT NULL DEFAULT 0,
    tool_calls_json TEXT,
    tokens_in       INTEGER NOT NULL DEFAULT 0,
    tokens_out      INTEGER NOT NULL DEFAULT 0,
    llm_latency_ms  INTEGER NOT NULL DEFAULT 0,
    latency_ms      INTEGER,
    fallback        TEXT,
    response_json   TEXT
);
"""


# Columns added after SCHEMA_VERSION 1. db.migrate() adds the missing ones (ALTER TABLE ADD COLUMN).
MIGRATION_COLUMNS = {
    "nutrition_references": [
        ("category", "TEXT"),
        ("sugars_g_per_100g", "REAL"),
        ("sodium_mg_per_100g", "REAL"),
        ("serving_size_g", "REAL"),
        ("serving_unit", "TEXT"),
        ("basis", "TEXT"),
        ("food_code", "TEXT"),
        ("source_url", "TEXT"),
        ("retrieved_at", "TEXT"),
        ("verification", "TEXT NOT NULL DEFAULT 'demo_mock'"),
        ("serving_size_ml", "REAL"),
        ("micro_verification", "TEXT"),
        ("source_file", "TEXT"),                       # bundled CSV the row came from (review R-5)
        ("retired", "INTEGER NOT NULL DEFAULT 0"),     # 1 = removed from its bundle: kept for past logs only
    ],
    "meal_log_items": [
        ("volume_ml", "REAL"),
    ],
    # M3 added this column to CREATE TABLE while still at v1 and never migrated it: a database created at
    # commit 768faa0 (M0/M1) failed every meal photo upload with HTTP 500 (pre-merge review MIG-01).
    "meal_images": [
        ("detected_regions", "TEXT"),
    ],
    # Task 1 (v3): per-product low-stock alert threshold (NULL = no alert). Additive only.
    "products": [
        ("low_stock_threshold", "INTEGER"),
    ],
    # Task 2 (v4): where a confirmed food label came from and what the model originally proposed
    # pre-merge review RAG-03 (v7): per-page extraction warnings (table / multi-column / image-based / little text)
    "manual_documents": [
        ("layout_flags", "TEXT"),
    ],
    "meal_items": [
        ("recognition_source", "TEXT"),  # on_device_vlm | external_vlm | manual | demo
        ("ai_label", "TEXT"),
        ("region_source", "TEXT"),
        ("recognition_id", "TEXT"),
    ],
}
