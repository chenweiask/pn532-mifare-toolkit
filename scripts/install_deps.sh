#!/usr/bin/env bash
# 安装/编译本工具依赖：libnfc、mfcuk、mfoc。
# macOS: 需要 Homebrew；Linux(Debian/Ubuntu): 需要 apt。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "== 平台检测 =="
case "$(uname -s)" in
  Darwin)
    command -v brew >/dev/null || { echo "缺少 Homebrew: https://brew.sh"; exit 1; }
    echo "macOS + Homebrew $(brew --version | head -1)"
    brew list libnfc >/dev/null 2>&1 || brew install libnfc
    brew list mfcuk  >/dev/null 2>&1 || brew install mfcuk
    ;;
  Linux)
    if command -v apt-get >/dev/null; then
      sudo apt-get update -qq
      sudo apt-get install -y libnfc-bin libnfc-dev mfoc mfcuk
    else
      echo "非 apt 系统，请自行安装 libnfc-bin / libnfc-dev / mfoc / mfcuk"
    fi
    ;;
  *)
    echo "不支持的系统: $(uname -s)"; exit 1
    ;;
esac

echo "== 编译 mfoc（Homebrew 没有打包，用源码编到 $ROOT/bin/mfoc）=="
if command -v mfoc >/dev/null 2>&1 && [ "$(uname -s)" = "Linux" ]; then
  echo "已用系统包安装的 mfoc: $(command -v mfoc)"
else
  bash "$ROOT/scripts/build_mfoc.sh"
fi

echo "== 自检 =="
for t in nfc-list mfcuk; do
  if command -v "$t" >/dev/null; then echo "  [ok] $t -> $(command -v "$t")"; else echo "  [!!] $t 未安装"; fi
done
if [ -x "$ROOT/bin/mfoc" ]; then
  echo "  [ok] mfoc -> $ROOT/bin/mfoc"
elif command -v mfoc >/dev/null; then
  echo "  [ok] mfoc -> $(command -v mfoc)"
else
  echo "  [!!] mfoc 未就绪"
fi

echo
echo "完成。接下来插上读卡器，运行："
echo "  python3 $ROOT/tools/probe.py     # 确认模块和卡能读到"
echo "  python3 $ROOT/app.py             # 起界面，浏览器打开"
echo "  bash $ROOT/scripts/build_app.sh  # 或打包成 macOS .app"
