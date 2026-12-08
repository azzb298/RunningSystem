#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
[[ "$(uname -sm)" == 'Darwin arm64' ]] || { echo 'Local source build supports macOS arm64 only. Use Compose elsewhere.'; exit 1; }
mkdir -p .tools/downloads
if [[ ! -f .tools/downloads/postgresql-17.12.tar.bz2 ]]; then
  curl -fL --retry 2 https://ftp.postgresql.org/pub/source/v17.12/postgresql-17.12.tar.bz2 -o .tools/downloads/postgresql-17.12.tar.bz2
fi
echo '9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55  .tools/downloads/postgresql-17.12.tar.bz2' | shasum -a 256 -c -
tar -xjf .tools/downloads/postgresql-17.12.tar.bz2 -C .tools
# Installed CLT defaults to a newer SDK that this machine's linker cannot parse.
export SDKROOT="${RUNNING_PG_SDK:-/Library/Developer/CommandLineTools/SDKs/MacOSX15.4.sdk}"
[[ -d "$SDKROOT" ]] || { echo 'Set RUNNING_PG_SDK to a compatible installed SDK.'; exit 1; }
cd .tools/postgresql-17.12
./configure --prefix="$RUNNING_ROOT/.tools/postgres" --without-icu --without-readline --without-zlib > ../downloads/postgres-configure.log 2>&1
make -j4 > ../downloads/postgres-build.log 2>&1
make install > ../downloads/postgres-install.log 2>&1
postgres --version
