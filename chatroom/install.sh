#!/usr/bin/env bash
# macOS / Linux 安装脚本，对应 install.bat。
set -euo pipefail
cd "$(dirname "$0")"

echo "============================================"
echo "  Agent Room - server setup"
echo "============================================"
echo

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[FAIL] 没找到 $PY。装 Python 3.10+ 后再跑一次。"
  exit 1
fi

if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "[FAIL] Python 版本太旧：$("$PY" -V 2>&1)"
  echo "       需要 3.10 以上。"
  exit 1
fi
echo "[1/4] Python: $("$PY" -V 2>&1)"
echo

if [ -x .venv/bin/python ]; then
  echo "[2/4] 虚拟环境 .venv 已存在，跳过"
else
  echo "[2/4] 创建虚拟环境 .venv ..."
  "$PY" -m venv .venv
  echo "      done"
fi
echo

echo "[3/4] 安装依赖（首次比较慢）..."
.venv/bin/python -m pip install --upgrade pip -q
if ! .venv/bin/python -m pip install -r requirements.txt -q; then
  echo "[FAIL] 依赖安装失败，通常是网络问题。"
  echo "       可换镜像：.venv/bin/python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple"
  exit 1
fi
echo "      done"
echo

echo "[4/4] 生成 config.json ..."
if [ -f config.json ]; then
  echo "      已存在，跳过（要重建加 python init_config.py --force）"
else
  .venv/bin/python init_config.py
fi
echo

echo "============================================"
echo "  完成"
echo "============================================"
echo
echo "下一步："
echo "  1) ./start_panel.sh   开桌面控制台（或 ./start.sh 无界面启动）"
echo "  2) .venv/bin/python doctor.py  自检"
echo "  3) 手机访问用隧道，例如：tailscale funnel --bg 8090"
echo
