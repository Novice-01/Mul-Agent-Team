#!/usr/bin/env bash
# 取消开机自启（macOS）
set -euo pipefail

LABEL="com.agentroom.server"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [ -f "$PLIST" ]; then
  launchctl unload "$PLIST" 2>/dev/null || true
  rm -f "$PLIST"
  echo "已取消开机自启，并停掉了后台服务。"
else
  echo "没有装过开机自启。"
fi
