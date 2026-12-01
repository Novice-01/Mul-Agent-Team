#!/usr/bin/env bash
# 打一个能双击的 AgentRoom.app（macOS）
#
# 说明：这个 .app 是「本机快捷方式」性质，里面记录的是当前目录的绝对路径，
# 用的是本目录的 .venv。换机器 / 挪目录后要重新跑一次这个脚本。
# 要做能分发给别人的包，用 PyInstaller（见 README）。
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  echo "[FAIL] .venv 不存在，先跑 ./install.sh"
  exit 1
fi
if [ ! -f core/server.py ]; then
  echo "[FAIL] core 不存在，先跑 ./sync-core.sh"
  exit 1
fi

APP="AgentRoom.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

HERE="$(pwd)"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Agent Room</string>
  <key>CFBundleDisplayName</key><string>Agent Room</string>
  <key>CFBundleIdentifier</key><string>com.agentroom.server</string>
  <key>CFBundleVersion</key><string>1.1</string>
  <key>CFBundleShortVersionString</key><string>1.1</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>AgentRoom</string>
  <key>LSMinimumSystemVersion</key><string>10.15</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
</dict>
</plist>
PLIST

# 启动器：把日志写到数据目录，双击后不会因为没终端而静默失败
cat > "$APP/Contents/MacOS/AgentRoom" <<LAUNCHER
#!/bin/sh
HERE="$HERE"
LOG="\$HOME/Library/Logs/AgentRoom.log"
mkdir -p "\$(dirname "\$LOG")"
cd "\$HERE" || exit 1
echo "--- \$(date) start ---" >> "\$LOG"
exec "\$HERE/.venv/bin/python" "\$HERE/app.py" "\$@" >> "\$LOG" 2>&1
LAUNCHER

chmod +x "$APP/Contents/MacOS/AgentRoom"

# 标记成「不是从网上下载的」，免得每次打开都被 Gatekeeper 拦
xattr -cr "$APP" 2>/dev/null || true

echo "已生成：$HERE/$APP"
echo
echo "  双击打开，或拖进 /Applications（拖走后仍指向 $HERE，别删这个目录）"
echo "  日志：~/Library/Logs/AgentRoom.log"
