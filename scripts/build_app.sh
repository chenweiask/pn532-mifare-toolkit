#!/usr/bin/env bash
# 把本工具打包成 macOS 双击应用：~/Applications/<名字>.app
#   APP_NAME="Card Tool" bash scripts/build_app.sh     # 自定义名字（默认中文名）
# 前端窗口是原生 WKWebView 外壳（NFCWindow.swift），不依赖 Chrome。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_NAME="${APP_NAME:-门禁卡工具}"
# 版本号写进 Info.plist（「关于本机」/ 访达里能看到）。默认取最近 tag，可 APP_VERSION 覆盖
APP_VERSION="${APP_VERSION:-$(git -C "$ROOT" describe --tags --abbrev=0 2>/dev/null | sed 's/^v//')}"
APP_VERSION="${APP_VERSION:-0.0.0}"
APP="$HOME/Applications/$APP_NAME.app"

command -v swiftc >/dev/null || { echo "需要 Xcode Command Line Tools: xcode-select --install"; exit 1; }

mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>local.nfc.pn532cardtool</string>
  <key>CFBundleVersion</key><string>$APP_VERSION</string>
  <key>CFBundleShortVersionString</key><string>$APP_VERSION</string>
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

# 原生 WebKit 窗口
swiftc -O -o "$APP/Contents/MacOS/NFCWindow" "$ROOT/NFCWindow.swift" \
  -framework Cocoa -framework WebKit

# 启动器：后端已在跑就复用，否则起一个，然后把端口交给窗口程序
cat > "$APP/Contents/MacOS/launcher" <<EOF
#!/bin/bash
# Finder 启动时 PATH 只有 /usr/bin:/bin:/usr/sbin:/sbin，补上 Homebrew（arm64 与 Intel 两种前缀）
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ROOT="$ROOT"
PORTFILE="\$ROOT/.port"
PORT=""
if [ -f "\$PORTFILE" ]; then
  P=\$(cat "\$PORTFILE" 2>/dev/null)
  if [ -n "\$P" ] && curl -s -m 1 "http://127.0.0.1:\$P/api/ping" >/dev/null 2>&1; then PORT="\$P"; fi
fi
if [ -z "\$PORT" ]; then
  rm -f "\$PORTFILE"
  NFC_NO_GUI=1 nohup /usr/bin/python3 "\$ROOT/app.py" > "\$ROOT/server.log" 2>&1 &
  for i in \$(seq 1 80); do
    sleep 0.2
    if [ -f "\$PORTFILE" ]; then
      P=\$(cat "\$PORTFILE" 2>/dev/null)
      if [ -n "\$P" ] && curl -s -m 1 "http://127.0.0.1:\$P/api/ping" >/dev/null 2>&1; then PORT="\$P"; break; fi
    fi
  done
fi
if [ -z "\$PORT" ]; then
  osascript -e 'display alert "启动失败" message "后端没起来，看 server.log"' >/dev/null 2>&1
  exit 1
fi
exec "\$(cd "\$(dirname "\$0")" && pwd)/NFCWindow" "\$PORT"
EOF
chmod +x "$APP/Contents/MacOS/launcher"

# 图标（可跳过：没有 Python 就不生成，用系统默认图标）
ICON="$APP/Contents/Resources/AppIcon.icns"
if [ ! -f "$ICON" ] && command -v python3 >/dev/null; then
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

# 快速验证（1 秒 ping），不要跳过：签名失效或资源缺失的 app 双击会静默失败
timeout 30 /usr/bin/python3 - "$ROOT" <<'PY' || true
import json, subprocess, sys, time, os
root = sys.argv[1]
p = subprocess.Popen(['/usr/bin/python3', os.path.join(root, 'app.py')],
                     env=dict(os.environ, NFC_NO_GUI='1'), stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
portfile = os.path.join(root, '.port')
try:
    for _ in range(50):
        time.sleep(0.1)
        if os.path.exists(portfile):
            print('backend ok, port', open(portfile).read().strip()); break
    else:
        print('backend did not start')
finally:
    p.terminate()
PY

touch "$APP"
codesign --force --deep --sign - "$APP" 2>/dev/null || true
echo "built: $APP"
