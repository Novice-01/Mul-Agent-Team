#!/usr/bin/env bash
# macOS / Linux 桌面控制台启动，对应 start_panel.bat。
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f config.json ]; then
  echo "config.json 不存在，先跑 ./install.sh"
  exit 1
fi

PY="python3"
[ -x .venv/bin/python ] && PY=".venv/bin/python"

# 桌面窗口依赖是可选的：装不上就用浏览器打开，功能一样
if ! "$PY" -c "import webview" >/dev/null 2>&1; then
  echo "首次运行，正在安装桌面窗口依赖 pywebview ..."
  "$PY" -m pip install -r requirements-desktop.txt -q || echo "  安装失败，将改用浏览器打开面板。"
fi

exec "$PY" desktop.py "$@"
