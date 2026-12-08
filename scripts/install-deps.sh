#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
(cd backend && uv sync --frozen)
(cd miniprogram && pnpm install --frozen-lockfile)
(cd admin && pnpm install --frozen-lockfile)
