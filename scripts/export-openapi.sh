#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
backend/.venv/bin/python - <<'PY'
import json
from pathlib import Path
import sys
sys.path.insert(0, 'backend')
from app.main import app
Path('docs/openapi.json').write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2) + '\n')
print('Exported docs/openapi.json (schemas only; no local configuration).')
PY
