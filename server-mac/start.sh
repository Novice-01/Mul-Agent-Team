#!/usr/bin/env bash
# 启动 Agent Room（macOS）
#   ./start.sh             开控制台窗口
#   ./start.sh --headless  只跑服务
#   ./start.sh --browser   用浏览器打开控制台
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  echo ".venv 不存在，先跑 ./install.sh"
  exit 1
fi

exec .venv/bin/python app.py "$@"
