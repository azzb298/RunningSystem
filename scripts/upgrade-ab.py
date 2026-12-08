#!/usr/bin/env python3
"""Back up and incrementally upgrade only this project's local development DB."""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from app.db import database_engine  # noqa: E402
from sqlalchemy import text  # noqa: E402

config = {k: v for k, v in dotenv_values(ROOT / '.env').items() if v is not None}
url = make_url(config['DATABASE_URL'])
if url.database != 'running_dev' or url.host not in ('127.0.0.1', 'localhost'):
    raise SystemExit('Refusing to upgrade anything except local running_dev')
backup = ROOT / '.local' / 'backups' / ('before-ab-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.dump')
backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
env = {**os.environ, 'PGHOST': url.host, 'PGPORT': str(url.port or 5432),
       'PGUSER': url.username, 'PGPASSWORD': url.password, 'PGDATABASE': url.database}
with open(backup, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as output:
    subprocess.run([str(ROOT / '.tools/postgres/bin/pg_dump'), '-Fc'], env=env, stdout=output, check=True)
engine = database_engine(config['DATABASE_URL'])
# Counts are evidence; no individual records, credentials or raw locations exported.
tables = ('run_sessions', 'track_points', 'run_events', 'run_reviews', 'task_credits')
with engine.begin() as connection:
    before = {t: connection.scalar(text(f'SELECT count(*) FROM {t}')) for t in tables}
    alembic = Config(str(ROOT / 'backend/alembic.ini'))
    alembic.set_main_option('script_location', str(ROOT / 'backend/alembic'))
    alembic.attributes['connection'] = connection
    command.upgrade(alembic, 'head')
    after = {t: connection.scalar(text(f'SELECT count(*) FROM {t}')) for t in tables}
    assert before == after, 'Migration changed historical record counts'
    legacy = connection.scalar(text("SELECT count(*) FROM run_sessions WHERE decision->>'status'='pending_review'"))
    manual = connection.scalar(text("SELECT count(*) FROM run_reviews"))
report = {'backup': str(backup.relative_to(ROOT)), 'before': before, 'after': after,
          'legacy_pending_review': legacy, 'legacy_review_audits': manual,
          'history_recalculated': False, 'revision': 'ab_organization'}
(ROOT / 'docs/evidence/ab-migration.json').write_text(json.dumps(report, indent=2) + '\n')
print('PASS: backup created, development database upgraded, history counts preserved.')
print('Evidence: docs/evidence/ab-migration.json')
engine.dispose()
