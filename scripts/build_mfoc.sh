#!/usr/bin/env bash
# 从源码编译 mfoc 到 <repo>/bin/mfoc（Homebrew / 多数发行版都不打包它）。
# 只用 clang/gcc + libnfc，不需要 autotools：源码包里没有 configure。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VER="${MFOC_VERSION:-0.10.7}"
WORK="$ROOT/build"
mkdir -p "$WORK" "$ROOT/bin"

if [ -x "$ROOT/bin/mfoc" ] && [ -z "${FORCE:-}" ]; then
  echo "已存在 $ROOT/bin/mfoc（FORCE=1 可强制重编）"; exit 0
fi

echo "== 下载 mfoc $VER =="
TAR="$WORK/mfoc-$VER.tar.gz"
[ -f "$TAR" ] || curl -fL --retry 3 -o "$TAR" \
  "https://github.com/nfc-tools/mfoc/archive/refs/tags/mfoc-$VER.tar.gz"
SRC="$WORK/mfoc-mfoc-$VER"
rm -rf "$SRC"; tar xzf "$TAR" -C "$WORK"

# 源码缺 autotools 生成的 config.h，mfoc 只用到 PACKAGE_VERSION 一个符号
printf '#define PACKAGE_VERSION "%s"\n' "$VER" > "$SRC/config.h"

case "$(uname -s)" in
  Darwin) PREFIX="$(brew --prefix 2>/dev/null || echo /usr/local)"; CC="${CC:-clang}"
          INC="-I$PREFIX/include"; LIB="-L$PREFIX/lib" ;;
  *)      CC="${CC:-cc}"; INC=""; LIB="" ;;
esac

echo "== 编译 =="
( cd "$SRC" && "$CC" -O2 -I. $INC -o "$ROOT/bin/mfoc" \
    src/crapto1.c src/crypto1.c src/mfoc.c src/mifare.c src/nfc-utils.c \
    $LIB -lnfc -lm )
echo "✔ $ROOT/bin/mfoc（$( "$ROOT/bin/mfoc" --help 2>&1 | head -1 )）"
