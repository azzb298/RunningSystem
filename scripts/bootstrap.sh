#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
[[ "$(uname -sm)" == 'Darwin arm64' ]] || { echo 'This local bootstrap supports macOS arm64 only.'; exit 1; }
mkdir -p .tools/downloads
download() { curl -fL --retry 2 "$1" -o "$2"; }
verify() { echo "$1  $2" | shasum -a 256 -c -; }
if [[ ! -x .tools/node-v24.22.3-darwin-arm64/bin/node ]]; then
  download https://nodejs.org/dist/v24.22.3/node-v24.22.3-darwin-arm64.tar.gz .tools/downloads/node.tar.gz
  verify ff6e17d4874b76d272212b908cc020d6e815fba5a6c7eaaa06add725840307fd .tools/downloads/node.tar.gz
  tar -xzf .tools/downloads/node.tar.gz -C .tools
fi
if [[ ! -x .tools/uv-aarch64-apple-darwin/uv ]]; then
  download https://github.com/astral-sh/uv/releases/download/0.13.10/uv-aarch64-apple-darwin.tar.gz .tools/downloads/uv.tar.gz
  verify e419bf07533bdbf48795fc793601c834dd79db57a8c49ce8e25cfe3a8639958d .tools/downloads/uv.tar.gz
  tar -xzf .tools/downloads/uv.tar.gz -C .tools
fi
uv python install --no-bin 3.12.16
if [[ ! -x .tools/pnpm/node_modules/.bin/pnpm ]]; then
  npm install --prefix .tools/pnpm --no-audit --no-fund pnpm@10.34.9
fi
node --version
pnpm --version
python3.12 --version
uv --version
echo 'Next: source scripts/env.sh (in each new terminal); scripts/install-deps.sh'
