#!/usr/bin/env python3
"""Restore the saved pre-A/B dump into a uniquely named disposable local DB."""
import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import psycopg
from dotenv import dotenv_values
from psycopg import sql
from sqlalchemy.engine import make_url

root = Path(__file__).resolve().parents[1]
config = dotenv_values(root / '.env')
url = make_url(config['DATABASE_URL'])
assert url.host in ('127.0.0.1', 'localhost') and url.database == 'running_dev'
evidence = json.loads((root / 'docs/evidence/ab-migration.json').read_text())
backup = (root / evidence['backup']).resolve()
assert backup.is_relative_to((root / '.local/backups').resolve()) and backup.is_file()
name = 'running_ab_restore_' + uuid4().hex
created = False
owner_args = dict(host=url.host, port=url.port, user='running_owner',
                  password=config['POSTGRES_ADMIN_PASSWORD'], dbname='postgres', autocommit=True)
report = {}
with psycopg.connect(**owner_args) as owner:
    try:
        owner.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(sql.Identifier(name), sql.Identifier(url.username)))
        created = True
        owner.execute(sql.SQL('REVOKE CONNECT ON DATABASE {} FROM PUBLIC').format(sql.Identifier(name)))
        env = {**os.environ, 'PGHOST': url.host, 'PGPORT': str(url.port), 'PGUSER': url.username,
               'PGPASSWORD': url.password, 'PGDATABASE': name}
        subprocess.run([str(root / '.tools/postgres/bin/pg_restore'), '--exit-on-error', '--no-owner', '--no-privileges', '-d', name, str(backup)], env=env, check=True, capture_output=True)
        with psycopg.connect(host=url.host, port=url.port, user=url.username, password=url.password, dbname=name) as restored:
            counts = {t: restored.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(t))).fetchone()[0] for t in evidence['before']}
            assert counts == evidence['before']
            invalid = restored.execute('SELECT count(*) FROM pg_constraint WHERE contype=\'f\' AND NOT convalidated').fetchone()[0]
            assert invalid == 0
            revision = restored.execute('SELECT version_num FROM alembic_version').fetchone()[0]
            report = {'restored_into_disposable_database': True, 'source_database_overwritten': False,
                      'restored_revision': revision, 'record_counts': counts, 'unvalidated_foreign_keys': invalid,
                      'backup': evidence['backup']}
    finally:
        if created:
            # Only the unique database this invocation created is eligible.
            assert name.startswith('running_ab_restore_') and name not in ('running_dev', 'running_test')
            owner.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))
            report['disposable_database_removed'] = True
(root / 'docs/evidence/ab-restore.json').write_text(json.dumps(report, indent=2) + '\n')
print('PASS: full dump restored into an isolated temporary DB; counts and foreign keys valid; temporary DB removed.')
