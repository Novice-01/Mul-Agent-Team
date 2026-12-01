#!/usr/bin/env bash
# 开机自启（macOS，launchd）
#
# 登录后在后台跑 ./start.sh --headless，不开窗口；控制台仍然手动双击 .app。
# 日志：~/Library/Logs/AgentRoom.log
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  echo "[FAIL] .venv 不存在，先跑 ./install.sh"
  exit 1
fi

HERE="$(pwd)"
LABEL="com.agentroom.server"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/AgentRoom.log"

mkdir -p "$HOME/Library/LaunchAgents" "$(dirname "$LOG")"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$HERE/.venv/bin/python</string>
    <string>$HERE/app.py</string>
    <string>--headless</string>
  </array>
  <key>WorkingDirectory</key><string>$HERE</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key><false/>
  </dict>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF

# 先卸载旧的（如果装过），再加载
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load -w "$PLIST"

echo "已安装：$PLIST"
echo
echo "  现在就跑起来了（--headless），下次登录也会自动起。"
echo "  看状态：launchctl list | grep agentroom"
echo "  看日志：tail -f \"$LOG\""
echo "  取消：  ./uninstall-autostart.sh"
