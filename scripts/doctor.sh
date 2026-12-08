#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
missing=0
uname -sm
for tool in node pnpm python3.12 uv; do
  if command -v "$tool" >/dev/null 2>&1; then
    printf '%s: %s\n' "$tool" "$(command -v "$tool")"
    "$tool" --version || missing=1
  else echo "MISSING: $tool"; missing=1; fi
done
if command -v pg_isready >/dev/null 2>&1; then
  postgres --version
  pg_isready -h 127.0.0.1 -p 55432 || missing=1
elif command -v docker >/dev/null 2>&1; then
  docker compose --env-file .env -f infra/compose.yaml ps db
else echo 'MISSING: project PostgreSQL or Docker'; missing=1; fi
if [[ -f .env ]]; then echo '.env exists (values hidden)'; else echo 'MISSING: .env'; missing=1; fi
if [[ -d /Applications/wechatwebdevtools.app || -d /Applications/微信开发者工具.app ]]; then
  echo 'WeChat DevTools found; opening/import and account capability still need verification.'
else echo 'PENDING PLATFORM: WeChat DevTools not found in common application locations.'; fi
echo 'True device verification remains pending; doctor does not validate hardware.'
exit "$missing"
