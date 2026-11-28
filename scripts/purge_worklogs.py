"""Apply the work-log retention policy (expired drafts, old photo files, soft-deleted logs past the keep window).

    python scripts/purge_worklogs.py            # dry run: counts only
    python scripts/purge_worklogs.py --apply

The server also runs this once at start-up. Policy: WORKLOG_DRAFT_TTL_HOURS, WORKLOG_PHOTO_RETENTION_DAYS,
WORKLOG_DELETED_KEEP_DAYS in .env (see docs/task4-data-policy.md).
"""
from __future__ import annotations

import argparse
import json

import _bootstrap  # noqa: F401

from backend.app.config import load_settings
from backend.app.db import connect, init_db
from backend.app.services import worklog_service


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true")
    a = p.parse_args(argv)
    settings = load_settings()
    conn = connect(settings.database_path)
    try:
        init_db(conn)
        print(json.dumps(worklog_service.purge(conn, settings, dry_run=not a.apply), ensure_ascii=False, indent=1))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
