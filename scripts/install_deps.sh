#!/usr/bin/env bash
# 安装/编译本工具依赖：libnfc、mfcuk、mfoc（macOS，需要 Homebrew）。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ "$(uname -s)" != "Darwin" ]; then
  echo "本工具面向 macOS，其他系统未做适配。"; exit 1
fi
command -v brew >/dev/null || { echo "缺少 Homebrew: https://brew.sh"; exit 1; }
echo "macOS + Homebrew $(brew --version | head -1)"

echo "== 安装 libnfc / mfcuk =="
brew list libnfc >/dev/null 2>&1 || brew install libnfc
brew list mfcuk  >/dev/null 2>&1 || brew install mfcuk

echo "== 编译 mfoc（Homebrew 没有打包，用源码编到 $ROOT/bin/mfoc）=="
bash "$ROOT/scripts/build_mfoc.sh"

echo "== 编译 nfckeys（用已知密钥读卡，不破解）=="
bash "$ROOT/scripts/build_nfckeys.sh"

echo "== 自检 =="
for t in nfc-list mfcuk; do
  if command -v "$t" >/dev/null; then echo "  [ok] $t -> $(command -v "$t")"; else echo "  [!!] $t 未安装"; fi
done
for t in mfoc nfckeys; do
  if [ -x "$ROOT/bin/$t" ]; then
    echo "  [ok] $t -> $ROOT/bin/$t"
  else
    echo "  [!!] $t 未就绪"
  fi
done

echo
echo "完成。接下来插上读卡器，运行："
echo "  python3 $ROOT/tools/probe.py     # 确认模块和卡能读到"
echo "  python3 $ROOT/app.py             # 起界面，浏览器打开"
echo "  bash $ROOT/scripts/build_app.sh  # 或打包成 macOS .app"
