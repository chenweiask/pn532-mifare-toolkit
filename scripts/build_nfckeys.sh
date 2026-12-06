#!/usr/bin/env bash
# 编译 nfckeys（用已知密钥读卡，不破解）到 <repo>/bin/nfckeys。
# 只依赖 libnfc：MIFARE 认证由 PN532 固件完成，主机不需要 Crypto1。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$ROOT/bin"

if [ -x "$ROOT/bin/nfckeys" ] && [ -z "${FORCE:-}" ]; then
  echo "已存在 $ROOT/bin/nfckeys（FORCE=1 可强制重编）"; exit 0
fi

command -v brew >/dev/null || { echo "需要 Homebrew"; exit 1; }
PREFIX="$(brew --prefix)"
CC="${CC:-clang}"

echo "== 编译 nfckeys =="
"$CC" -O2 -Wall -I"$PREFIX/include" -o "$ROOT/bin/nfckeys" "$ROOT/nfckeys.c" \
  -L"$PREFIX/lib" -lnfc
echo "✔ $ROOT/bin/nfckeys"
