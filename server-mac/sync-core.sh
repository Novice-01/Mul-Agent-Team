#!/usr/bin/env bash
# 把共享内核复制到 ./core，让这个目录能单独拷走。
# 开发时也可以不复制，app.py 会直接用 ../chatroom（改内核立刻生效）。
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f ../chatroom/server.py ]; then
  echo "[FAIL] ../chatroom/server.py 不存在，请在仓库里运行这个脚本"
  exit 1
fi

echo "同步内核：../chatroom → ./core ..."
mkdir -p core

# rsync 在 macOS 自带，排除运行期产物和本地配置
rsync -a --delete \
  --exclude '.venv' --exclude '__pycache__' --exclude 'backups' \
  --exclude '.git' --exclude '*.db' --exclude '*.db-wal' --exclude '*.db-shm' \
  --exclude 'config.json' --exclude 'sessions_state.json' \
  --exclude '*.log' --exclude '*.pyc' \
  ../chatroom/ core/

echo "    完成：$(pwd)/core"
