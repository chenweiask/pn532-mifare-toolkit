#!/usr/bin/env bash
# 打包成能发出去的 DMG：dist/<名字>-<版本>-<架构>.dmg
#
#   bash scripts/make_dmg.sh
#   APP_NAME="Card Tool" bash scripts/make_dmg.sh
#   DMG_NAME=card-tool-1.2.0-arm64.dmg bash scripts/make_dmg.sh   # 只改 dmg 文件名
#   CODESIGN_ID="Developer ID Application: 你的名字 (TEAMID)" NOTARY_PROFILE=acprofile \
#     bash scripts/make_dmg.sh          # 正式签名 + 公证（需要 Apple 开发者账号）
#
# 和 build_app.sh 的区别：build_app.sh 生成的 .app 只是个壳，直接跑仓库里的 app.py，
# 换台机器、换个路径就用不了。这里把 app.py / static / mfoc / nfckeys 以及它们
# 依赖的 libnfc、libusb 一起塞进 app 包（install_name 改成 @executable_path），
# 拷到任何一台 macOS 上双击都能用；数据写到 ~/Library/Application Support/<名字>。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_NAME="${APP_NAME:-门禁卡工具}"
# 版本号：APP_VERSION 优先；否则取最近的 tag 并去掉 v 前缀（v1.0.0 → 1.0.0）。
# 不用 `describe --always`：工作区有未提交改动时会得到 v1.0.0-3-gabc1234，
# dmg 名字和 Info.plist 里都没法看。
VER="${APP_VERSION:-$(git -C "$ROOT" describe --tags --abbrev=0 2>/dev/null | sed 's/^v//')}"
VER="${VER:-0.0.0}"     # 没指定也没有 tag（比如下载的 zip）时的兜底
OUT="$ROOT/dist"
APP="$OUT/$APP_NAME.app"
RES="$APP/Contents/Resources"
MACOS="$APP/Contents/MacOS"
SIGN="${CODESIGN_ID:--}"          # 默认 ad-hoc 签名

command -v swiftc >/dev/null || { echo "需要 Xcode Command Line Tools: xcode-select --install"; exit 1; }
command -v hdiutil >/dev/null || { echo "缺少 hdiutil（macOS 自带）"; exit 1; }
for t in bin/mfoc bin/nfckeys; do
  if [ ! -x "$ROOT/$t" ]; then
    echo "缺少 ${t}，先编译：bash scripts/install_deps.sh"
    exit 1
  fi
done

echo "== 0/6 清理 =="
rm -rf "$APP"
mkdir -p "$MACOS" "$RES/app" "$RES/bin" "$RES/lib" "$OUT"

echo "== 1/6 Info.plist + 原生窗口 + 图标 =="
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>local.nfc.pn532cardtool</string>
  <key>CFBundleVersion</key><string>$VER</string>
  <key>CFBundleShortVersionString</key><string>$VER</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>launcher</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppTransportSecurity</key>
  <dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
EOF

swiftc -O -o "$MACOS/NFCWindow" "$ROOT/NFCWindow.swift" -framework Cocoa -framework WebKit

ICON="$RES/AppIcon.icns"
if command -v python3 >/dev/null; then
  TMPD="$(mktemp -d)"
  python3 "$ROOT/tools/gen_icon.py" "$TMPD/iconsrc" >/dev/null 2>&1 || true
  PNG="$TMPD/iconsrc/icon_1024x1024.png"
  if [ -f "$PNG" ]; then
    ICONSET="$TMPD/AppIcon.iconset"; mkdir -p "$ICONSET"
    for s in 16 32 128 256 512; do
      sips -z $s $s "$PNG" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
      sips -z $((s*2)) $((s*2)) "$PNG" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
    done
    cp "$PNG" "$ICONSET/icon_512x512@2x.png"
    iconutil -c icns "$ICONSET" -o "$ICON" || true
  fi
  rm -rf "$TMPD"
fi

echo "== 2/6 Python 后端 + 前端 =="
cp "$ROOT/app.py" "$ROOT/pn532.py" "$RES/app/"
mkdir -p "$RES/app/static"
cp "$ROOT/static/index.html" "$RES/app/static/"

echo "== 3/6 mfoc / nfckeys + libnfc（自带 dylib）=="
cp "$ROOT/bin/mfoc" "$ROOT/bin/nfckeys" "$RES/bin/"
chmod +x "$RES/bin/mfoc" "$RES/bin/nfckeys"

# Homebrew 装的 dylib 放在 opt/<formula>/lib 下，按文件名找回来
find_lib() {
  local name="$1" src
  for p in /opt/homebrew/opt /usr/local/opt; do
    src="$(ls -d "$p"/*/lib/"$name" 2>/dev/null | head -1 || true)"
    if [ -n "$src" ]; then echo "$src"; return 0; fi
  done
  return 1
}

# 递归把二进制用到的 Homebrew dylib 拷进 Resources/lib
bundle_deps() {
  local f="$1" dep base src
  while IFS= read -r dep; do
    case "$dep" in
      /opt/homebrew/*|/usr/local/*)
        base="$(basename "$dep")"
        if [ ! -f "$RES/lib/$base" ]; then
          src="$(find_lib "$base" || echo "$dep")"
          cp -f "$src" "$RES/lib/$base"
          chmod u+w "$RES/lib/$base"
          bundle_deps "$RES/lib/$base"
        fi
        ;;
    esac
  done < <(otool -L "$f" | tail -n +2 | awk '{print $1}')
}
bundle_deps "$RES/bin/mfoc"
bundle_deps "$RES/bin/nfckeys"

# 依赖路径全改成包内相对路径（bin/ 里的可执行文件找 ../lib，dylib 用 @loader_path）
rewrite() {   # $1=文件 $2=包内前缀
  local f="$1" tmpl="$2" dep base
  while IFS= read -r dep; do
    case "$dep" in
      /opt/homebrew/*|/usr/local/*)
        base="$(basename "$dep")"
        install_name_tool -change "$dep" "$tmpl/$base" "$f" 2>/dev/null || true
        ;;
    esac
  done < <(otool -L "$f" | tail -n +2 | awk '{print $1}')
}
# 注意：mfoc / nfckeys 在 Contents/Resources/bin 里，@executable_path 就是那个目录
rewrite "$RES/bin/mfoc" "@executable_path/../lib"
rewrite "$RES/bin/nfckeys" "@executable_path/../lib"
for d in "$RES/lib"/*.dylib; do
  install_name_tool -id "@loader_path/$(basename "$d")" "$d" 2>/dev/null || true
  rewrite "$d" "@loader_path"
done

echo "== 4/6 启动器 =="
cat > "$MACOS/launcher" <<'SH'
#!/bin/bash
# 启动器：后端已经在跑就复用，否则起一个，再把端口交给原生窗口。
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export PYTHONDONTWRITEBYTECODE=1          # app 包可能只读（比如直接从 dmg 里双击）
MACOS_DIR="$(cd "$(dirname "$0")" && pwd)"
RES_DIR="$(cd "$MACOS_DIR/../Resources" && pwd)"
DATA="${NFC_HOME:-$HOME/Library/Application Support/__APP_NAME__}"
PORTFILE="$DATA/.port"
LOG="$DATA/server.log"

mkdir -p "$DATA/dumps" "$DATA/tmp" 2>/dev/null || {
  osascript -e "display alert \"无法创建数据目录\" message \"$DATA\"" >/dev/null 2>&1
  exit 1
}
# 日志别无限增长：超过 2MB 就轮转一份
if [ -f "$LOG" ] && [ "$(stat -f%z "$LOG" 2>/dev/null || echo 0)" -gt 2000000 ]; then
  mv -f "$LOG" "$LOG.old"
fi

ping_port() { [ -n "${1:-}" ] && curl -s -m 1 "http://127.0.0.1:$1/api/ping" >/dev/null 2>&1; }

PORT=""
if [ -f "$PORTFILE" ]; then
  P="$(cat "$PORTFILE" 2>/dev/null)"
  if ping_port "$P"; then PORT="$P"; fi
fi

if [ -z "$PORT" ]; then
  rm -f "$PORTFILE"
  if ! /usr/bin/python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
    osascript -e 'display alert "缺少 Python 3" message "后端用的是 macOS 自带的 Python 3，需要先装 Xcode 命令行工具。点「确定」后会弹出安装窗口，装完再打开本程序。"' >/dev/null 2>&1
    xcode-select --install >/dev/null 2>&1 || true
    exit 1
  fi
  NFC_NO_GUI=1 NFC_HOME="$DATA" nohup /usr/bin/python3 "$RES_DIR/app/app.py" >>"$LOG" 2>&1 &
  for _ in $(seq 1 100); do
    sleep 0.2
    if [ -f "$PORTFILE" ]; then
      P="$(cat "$PORTFILE" 2>/dev/null)"
      if ping_port "$P"; then PORT="$P"; break; fi
    fi
  done
fi

if [ -z "$PORT" ]; then
  osascript -e "display alert \"启动失败\" message \"后端没起来，看日志：$LOG\"" >/dev/null 2>&1
  exit 1
fi

# 打包自检用：只报端口，不开窗口
if [ "${NFC_SELFTEST:-}" = "1" ]; then echo "port=$PORT"; exit 0; fi

exec "$MACOS_DIR/NFCWindow" "$PORT"
SH
sed -i '' "s|__APP_NAME__|$APP_NAME|g" "$MACOS/launcher"
chmod +x "$MACOS/launcher"

echo "== 5/6 签名 + 自检 =="
for d in "$RES/lib"/*.dylib; do codesign --force --sign "$SIGN" "$d" >/dev/null 2>&1 || true; done
for b in "$RES/bin/mfoc" "$RES/bin/nfckeys" "$MACOS/NFCWindow"; do
  codesign --force --sign "$SIGN" "$b" >/dev/null 2>&1 || true
done
codesign --force --sign "$SIGN" "$APP" >/dev/null 2>&1 || true

# 不能还留着 Homebrew 的绝对路径，否则换台没装过 brew 的机器就跑不起来
bad=0
for f in "$RES/bin/mfoc" "$RES/bin/nfckeys" "$RES"/lib/*.dylib; do
  if otool -L "$f" | tail -n +2 | grep -qE '^[[:space:]]*/(opt/homebrew|usr/local)/'; then
    echo "  [!!] $f 仍依赖 Homebrew 路径"; bad=1
  fi
done
if [ "$bad" = 0 ]; then echo "  依赖都在包内 ✔"; fi

# 光看 otool 不够：真跑一下，确认 dyld 能从包里把 libnfc 找出来
if "$RES/bin/mfoc" --help 2>&1 | grep -q 'Library not loaded'; then
  echo "  [!!] mfoc 加载不到包内的 libnfc"; bad=1
fi
if "$RES/bin/nfckeys" 2>&1 | grep -q 'Library not loaded'; then
  echo "  [!!] nfckeys 加载不到包内的 libnfc"; bad=1
fi
if [ "$bad" = 0 ]; then echo "  mfoc / nfckeys 能跑 ✔"; fi

# 真起一次后端（临时数据目录，不碰用户数据，不开窗口）
TESTDATA="$(mktemp -d)"
if NFC_SELFTEST=1 NFC_HOME="$TESTDATA" NFC_PORT=8899 "$MACOS/launcher" > "$TESTDATA/out" 2>&1; then
  TP="$(sed -n 's/^port=//p' "$TESTDATA/out" | head -1)"
  if curl -s -m 2 -o /dev/null "http://127.0.0.1:$TP/"; then
    echo "  后端启动 OK（端口 ${TP}）✔"
  else
    echo "  [!!] 后端没响应"; bad=1
  fi
  curl -s -m 2 -X POST "http://127.0.0.1:$TP/api/quit" >/dev/null 2>&1 || true
else
  echo "  [!!] 启动自检失败"; cat "$TESTDATA/out"; bad=1
fi

# 后端是不是真的找到了包内的 mfoc / nfckeys？.app 里 app.py 在 Resources/app、
# 二进制在 Resources/bin，路径算错时读卡会报「mfoc 未找到」——只 ping / 查不出来。
TOOLS="$(NFC_HOME="$TESTDATA" /usr/bin/python3 - "$RES/app" <<'PY'
import importlib.util, os, sys
d = sys.argv[1]
sys.path.insert(0, d)
spec = importlib.util.spec_from_file_location('appmod', os.path.join(d, 'app.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
print('MFOC=' + (m.MFOC or '-'))
print('NFCKEYS=' + (m.NFCKEYS or '-'))
PY
)" || TOOLS=""
MF="$(printf '%s\n' "$TOOLS" | sed -n 's/^MFOC=//p')"
NK="$(printf '%s\n' "$TOOLS" | sed -n 's/^NFCKEYS=//p')"
if [ "$MF" = "$RES/bin/mfoc" ] && [ "$NK" = "$RES/bin/nfckeys" ]; then
  echo "  后端能定位包内 mfoc / nfckeys ✔"
else
  echo "  [!!] 后端没定位到包内工具（MFOC=$MF NFCKEYS=$NK），读卡会报「mfoc 未找到」"
  bad=1
fi
rm -rf "$TESTDATA"
if [ "$bad" != 0 ]; then echo "打包有问题，不出 DMG"; exit 1; fi

ARCH="$(lipo -archs "$MACOS/NFCWindow" 2>/dev/null | tr ' ' '_')"
# GitHub Release 会把资产名里的中文吃掉（门禁卡工具 → "-"），CI 里用 DMG_NAME 换成 ASCII 名
DMG="$OUT/${DMG_NAME:-$APP_NAME-$VER-${ARCH:-universal}.dmg}"

echo "== 6/6 生成 DMG =="
STAGE="$OUT/dmgroot"
rm -rf "$STAGE"; mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"

# 卷里放一份「怎么打开」说明：macOS 15 起 Gatekeeper 的弹窗只有「完成 / 移到废纸篓」，
# 不写清楚的话对方会以为安装包坏了
cat > "$STAGE/首次打开说明.txt" <<EOF
$APP_NAME $VER —— 第一次打开请看这里

把「${APP_NAME}.app」拖进「应用程序」，然后双击。macOS 第一次会拦住它，弹窗写着
「Apple 无法验证“${APP_NAME}”是否包含可能危害 Mac 安全或泄漏隐私的软件」，
并且只有「完成」和「移到废纸篓」两个按钮。

这不是中毒，也不是包坏了：这个 App 是 ad-hoc 签名，没有 Apple 开发者证书、没做公证。
macOS 15（Sequoia）起「右键 → 打开」的绕过方式已被取消，所以请这样做（做一次就够）：

  方法一
    1. 点「完成」（不要点「移到废纸篓」）
    2. 打开「系统设置」→「隐私与安全性」，滚到最下面「安全性」一段
    3. 那里写着「“${APP_NAME}” 已被阻止…」，点「仍要打开」，输指纹或密码
    4. 再双击 App，弹窗里点「打开」。以后不会再问。

  方法二（终端一条命令，效果一样）
    xattr -dr com.apple.quarantine "/Applications/${APP_NAME}.app"

  方法三
    用 curl 重新下载 dmg（浏览器会给下载的文件打上隔离标记，curl 不会），装完直接双击。

数据都存在 ~/Library/Application Support/${APP_NAME}/（dumps、日志 server.log 都在里面）。
卸载：把 App 拖到废纸篓，再删掉上面那个目录。
EOF
rm -f "$DMG"
hdiutil create -volname "$APP_NAME" -srcfolder "$STAGE" -fs HFS+ -format UDZO -quiet -ov "$DMG"
rm -rf "$STAGE"

# 有开发者证书时可顺带公证（公证过才能真正双击无警告）
if [ -n "${NOTARY_PROFILE:-}" ] && [ "$SIGN" != "-" ]; then
  echo "== 公证（notarytool）=="
  xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG"
fi

echo
echo "✔ $DMG ($(du -h "$DMG" | cut -f1))"
if [ "$SIGN" = "-" ]; then
  cat <<'TIP'
注意：这里只是 ad-hoc 签名，从网上下载后首次打开会被 Gatekeeper 拦，弹窗只有「完成 / 移到废纸篓」
（macOS 15 起「右键 → 打开」已失效）。dmg 里已经附了「首次打开说明.txt」，也可以直接告诉对方：
  xattr -dr com.apple.quarantine /Applications/门禁卡工具.app
或者让对方用 curl 下载 dmg（浏览器下载才带隔离标记）。
要彻底免警告，得用 Apple 开发者证书签（CODESIGN_ID=...）并公证（NOTARY_PROFILE=...）。
TIP
fi
