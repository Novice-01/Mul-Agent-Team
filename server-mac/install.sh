#!/usr/bin/env bash
# Agent Room 服务端安装（macOS）
set -euo pipefail
cd "$(dirname "$0")"

echo "============================================"
echo "  Agent Room - macOS server setup"
echo "============================================"
echo

# ---------- 1. Python ----------
PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[FAIL] 没找到 $PY。"
  echo "       装 Python 3.10+：https://www.python.org/downloads/  或  brew install python"
  exit 1
fi
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "[FAIL] Python 太旧：$("$PY" -V 2>&1)，需要 3.10 以上"
  exit 1
fi
echo "[1/5] Python: $("$PY" -V 2>&1)"
echo

# ---------- 2. 内核 ----------
echo "[2/5] 准备内核 ..."
if [ -f core/server.py ]; then
  echo "      core/ 已存在，跳过同步（要更新跑 ./sync-core.sh）"
elif [ -f ../chatroom/server.py ]; then
  ./sync-core.sh
else
  echo "[FAIL] 没有内核。把 chatroom 目录放在旁边，或先跑 ./sync-core.sh"
  exit 1
fi
echo

# ---------- 3. 虚拟环境 ----------
echo "[3/5] 创建虚拟环境 .venv ..."
if [ -x .venv/bin/python ]; then
  echo "      已存在，跳过"
else
  "$PY" -m venv .venv
  echo "      done"
fi
echo

# ---------- 4. 依赖 ----------
echo "[4/5] 安装依赖（首次比较慢）..."
.venv/bin/python -m pip install --upgrade pip -q
if ! .venv/bin/python -m pip install -r core/requirements.txt -q; then
  echo "[FAIL] 依赖安装失败，通常是网络问题。"
  echo "       换镜像：.venv/bin/python -m pip install -r core/requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple"
  exit 1
fi
# 桌面窗口是可选的：装不上就用浏览器打开，不影响服务
.venv/bin/python -m pip install -r core/requirements-desktop.txt -q \
  || echo "      [warn] pywebview 没装上，控制台会用浏览器打开"
echo

# ---------- 5. 数据目录 + 配置 ----------
echo "[5/5] 准备数据目录 ..."
HOME_DIR="${AGENTROOM_HOME:-$HOME/Library/Application Support/AgentRoom}"
mkdir -p "$HOME_DIR/work"
export CHATROOM_CONFIG="$HOME_DIR/config.json"
export CHATROOM_DB="$HOME_DIR/chatroom.db"
export CHATROOM_STATE="$HOME_DIR/sessions_state.json"

if [ -f "$CHATROOM_CONFIG" ]; then
  echo "      配置已存在：$CHATROOM_CONFIG"
else
  .venv/bin/python core/init_config.py --workdir "$HOME_DIR/work"
fi
echo

echo "============================================"
echo "  完成"
echo "============================================"
echo
echo "  数据目录 : $HOME_DIR"
echo "  开控制台 : ./start.sh            （或双击 AgentRoom.app，先跑 ./build-app.sh）"
echo "  只跑服务 : ./start.sh --headless"
echo "  自检     : .venv/bin/python core/doctor.py"
echo "  开机自启 : ./install-autostart.sh"
echo
echo "  手机访问用隧道：tailscale funnel --bg 8090"
echo
