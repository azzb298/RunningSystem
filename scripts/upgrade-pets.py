#!/usr/bin/env python3
"""Back up local running_dev, add pet tables, preserve historical data."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from alembic import command
from alembic.config import Config
from app.db import database_engine


def main():
    config = dotenv_values(ROOT / ".env")
    url = make_url(config["DATABASE_URL"])
    if url.database != "running_dev" or url.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("Only local running_dev may be upgraded")
    backup = (
        ROOT
        / ".local/backups"
        / ("before-pets-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + ".dump")
    )
    backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = {
        **os.environ,
        "PGHOST": url.host,
        "PGPORT": str(url.port or 5432),
        "PGUSER": url.username,
        "PGPASSWORD": url.password,
        "PGDATABASE": url.database,
    }
    with open(backup, "xb", opener=lambda p, f: os.open(p, f, 0o600)) as output:
        subprocess.run(
            [str(ROOT / ".tools/postgres/bin/pg_dump"), "-Fc"],
            env=env,
            stdout=output,
            check=True,
        )
    engine = database_engine(config["DATABASE_URL"])
    tables = (
        "run_sessions",
        "track_points",
        "run_events",
        "task_credits",
        "run_reviews",
    )
    try:
        with engine.begin() as connection:
            before = {
                t: connection.scalar(text(f"SELECT count(*) FROM {t}")) for t in tables
            }
            cfg = Config(str(ROOT / "backend/alembic.ini"))
            cfg.set_main_option("script_location", str(ROOT / "backend/alembic"))
            cfg.attributes["connection"] = connection
            command.upgrade(cfg, "pet_prototype")
            after = {
                t: connection.scalar(text(f"SELECT count(*) FROM {t}")) for t in tables
            }
            assert before == after, "Historical row counts changed"
            revision = connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
        report = {
            "backup": str(backup.relative_to(ROOT)),
            "before": before,
            "after": after,
            "revision": revision,
            "history_recalculated": False,
        }
        (ROOT / "docs/evidence/pet-migration.json").write_text(
            json.dumps(report, indent=2) + "\n"
        )
        print("PASS: local pet migration applied; historical row counts preserved.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
