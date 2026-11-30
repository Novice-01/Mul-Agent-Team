#!/usr/bin/env bash
# macOS / Linux 无界面启动，对应 start.bat。
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f config.json ]; then
  echo "config.json 不存在，先跑 ./install.sh"
  exit 1
fi

PY="python3"
[ -x .venv/bin/python ] && PY=".venv/bin/python"

PORT="$("$PY" -c "import json;print(json.load(open('config.json')).get('port', 8090))")"

echo
echo "  Agent Room  http://127.0.0.1:${PORT}/"
echo "  控制台面板  http://127.0.0.1:${PORT}/panel   (或 ./start_panel.sh 开原生窗口)"
echo "  Ctrl+C 停止"
echo
exec "$PY" -m uvicorn server:app --host 0.0.0.0 --port "$PORT"
