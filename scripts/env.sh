#!/usr/bin/env bash
# Source this file from any new terminal: source scripts/env.sh
RUNNING_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
# zsh uses a different source-file expression.
if [ -n "${ZSH_VERSION:-}" ]; then
  RUNNING_ROOT="$(cd "$(dirname "${(%):-%x}")/.." && pwd)"
fi
export RUNNING_ROOT
export PATH="$RUNNING_ROOT/.tools/node-v24.22.3-darwin-arm64/bin:$RUNNING_ROOT/.tools/pnpm/node_modules/.bin:$RUNNING_ROOT/.tools/uv-aarch64-apple-darwin:$RUNNING_ROOT/.tools/python/cpython-3.12.16-macos-aarch64-none/bin:$RUNNING_ROOT/.tools/postgres/bin:$PATH"
export UV_PYTHON_INSTALL_DIR="$RUNNING_ROOT/.tools/python"
export UV_CACHE_DIR="$RUNNING_ROOT/.tools/uv-cache"
export UV_PYTHON_BIN_DIR="$RUNNING_ROOT/.tools/bin"
export npm_config_cache="$RUNNING_ROOT/.tools/npm-cache"
export PNPM_HOME="$RUNNING_ROOT/.tools/pnpm-home"
