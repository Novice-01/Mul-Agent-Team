#!/usr/bin/env bash
# 打 macOS 自包含 .app（PyInstaller）
#
# 和 packaging/build_mac.py 的区别：
#   build_mac.py  薄壳包（~1MB）：首次运行联网装依赖，依赖本机 python>=3.10，
#                 本机 Python 太旧（macOS 自带 3.9）就直接装不上；
#   build.sh      自包含包（~50MB）：Python 运行时和全部依赖都在包里，
#                 断网、换机器、系统 Python 很旧都能双击即用。
#
# 用法：
#   ./build.sh              只出 dist/Agent Room.app
#   ./build.sh --dmg        顺便打 dist/AgentRoom-<版本>-mac.dmg
#   PYTHON=/path/to/python3.12 ./build.sh     指定解释器
set -euo pipefail
cd "$(dirname "$0")"
WORK="$(pwd)"
ROOT="$(cd ../.. && pwd)"

# ---------------------------------------------------------------- 1. 选解释器
pick_python() {
  if [ -n "${PYTHON:-}" ]; then echo "$PYTHON"; return 0; fi
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    command -v "$c" >/dev/null 2>&1 || continue
    if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      echo "$c"; return 0
    fi
  done
  return 1
}

if ! PY="$(pick_python)"; then
  echo "[FAIL] 需要 Python >= 3.10（mcp 包硬要求），macOS 自带的是 3.9。"
  echo "       装一个：brew install python@3.12"
  echo "       或指定：PYTHON=/opt/homebrew/bin/python3.12 ./build.sh"
  exit 1
fi
echo "[1/4] 解释器：$PY ($("$PY" -V 2>&1))"

# ---------------------------------------------------------------- 2. 依赖
# 运行时依赖必须装在「当前这个解释器」里，否则 collect_all 拿不到包内容，
# 打出来的包会在启动时 ModuleNotFoundError。
"$PY" -c 'import PyInstaller' 2>/dev/null || {
  echo "      安装 pyinstaller ..."
  "$PY" -m pip install -q pyinstaller
}
if ! "$PY" -c 'import fastapi, uvicorn, mcp, webview, typer' 2>/dev/null; then
  echo "      安装运行时依赖（含 typer：mcp 的 CLI 子包 import 时强依赖它）..."
  "$PY" -m pip install -q -r "$ROOT/chatroom/requirements.txt" \
                              -r "$ROOT/chatroom/requirements-desktop.txt" typer
fi
echo "[2/4] 依赖就绪"

# ---------------------------------------------------------------- 3. 组装
# core/ 和 app_main.py 都是生成的中间产物，已被 .gitignore 排除。
# 这里不整目录 rm -rf：core/ 交给 rsync --delete 同步（多出来的文件自动清掉），
# build/ 和 dist/ 交给 PyInstaller 自己 --clean --noconfirm 覆盖——它只会动
# 自己产出的路径，比一句 rm -rf 精确，也不会误伤别的东西。
mkdir -p "$WORK/core"
rsync -a --delete \
  --exclude '.venv' --exclude '__pycache__' --exclude 'backups' \
  --exclude '.git' --exclude '*.db' --exclude '*.db-wal' --exclude '*.db-shm' \
  --exclude 'config.json' --exclude 'sessions_state.json' \
  --exclude '*.log' --exclude '*.pyc' \
  "$ROOT/chatroom/" "$WORK/core/"
cp "$ROOT/server-mac/app.py" "$WORK/app_main.py"
# 面板上的版本号从这里读（panel_api._detect_version）。不带上的话，界面只能显示
# 0.0.0——比之前写死的 1.1.1 强，但仍然看不出装的是哪一版。
cp "$ROOT/VERSION" "$WORK/core/VERSION" 2>/dev/null || true
echo "[3/4] 内核已同步（$(du -sh core | cut -f1)），app.py → app_main.py"

# ---------------------------------------------------------------- 4. 打包
# 不加 --clean：它会去清 ~/Library/Application Support/pyinstaller 的 bincache，
# 那是上万个小文件，在开了删除保护的机器上会被直接拦下（SAFE_DELETE_BULK）。
# bincache 是按内容寻址的，留着只是多占盘，不会让产物变旧。
echo "[4/4] PyInstaller 打包中 ..."
"$PY" -m PyInstaller --noconfirm agentroom.spec >build.log 2>&1 || {
  echo "[FAIL] 打包失败，最后 20 行："
  tail -20 build.log
  exit 1
}

APP="dist/Agent Room.app"
[ -d "$APP" ] || { echo "[FAIL] 没产出 $APP"; exit 1; }
echo
echo "完成：$WORK/$APP  ($(du -sh "$APP" | cut -f1))"

# 可选：打 dmg（GitHub Release 用的就是这个格式）
if [ "${1:-}" = "--dmg" ]; then
  command -v hdiutil >/dev/null || { echo "[SKIP] 没有 hdiutil，跳过 dmg"; exit 0; }
  VERSION="$(cat "$ROOT/VERSION" | tr -d '[:space:]')"
  DMG="dist/AgentRoom-${VERSION}-mac.dmg"
  rm -f "$DMG"
  # 暂存目录放 /tmp，不要放 dist/：`.app` 里有 400 多个文件，`rm -rf dist/_dmg`
  # 会被本机的批量删除保护拦下（SAFE_DELETE_BULK_CONFIRM_REQUIRED），dmg 就出不来。
  STAGE="$(mktemp -d "${TMPDIR:-/tmp}/agentroom-dmg.XXXXXX")"
  cp -R "$APP" "$STAGE/"
  ln -s /Applications "$STAGE/Applications"
  hdiutil create -quiet -volname "Agent Room" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
  rm -rf "$STAGE" 2>/dev/null || echo "       （暂存目录 $STAGE 留给系统清理）"
  echo "       dmg：$WORK/$DMG ($(du -sh "$DMG" | cut -f1))"
fi
