#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
[[ -f .env ]] || { echo 'Run python3 scripts/init-env.py first.'; exit 1; }
# dotenv is parsed as data, never sourced as shell code. Do not print config.
backend/.venv/bin/python - <<'PY'
import os
import subprocess
from dotenv import dotenv_values
config = {k: v for k, v in dotenv_values('.env').items() if v is not None}
if not config.get('DATABASE_URL') or not config.get('TEST_DATABASE_URL'):
    raise SystemExit('Both development and isolated test database URLs are required.')
subprocess.run(['.venv/bin/ruff', 'check', 'app', 'tests', 'alembic'], cwd='backend', check=True)
# Only database URLs reach tests; development feature flags and API keys
# must not change test defaults or reach the test process.
test_env = {k: v for k, v in os.environ.items()
            if k in {'PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'SYSTEMROOT'}}
test_env.update(TEST_DATABASE_URL=config['TEST_DATABASE_URL'],
                DATABASE_URL=config['DATABASE_URL'], APP_ENV='test',
                PET_ENABLED='false', LLM_PROVIDER='mock')
subprocess.run(['.venv/bin/pytest', '-q'], cwd='backend', env=test_env, check=True)
PY
(cd miniprogram && pnpm test && pnpm build)
(cd admin && pnpm test && pnpm build)
echo 'PASS: backend checks, real PostgreSQL isolation test, device adapter simulations, both frontend builds.'
echo 'Not included: DevTools import, account capabilities, live services or true device tests.'
