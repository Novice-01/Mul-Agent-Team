#!/bin/bash
# 双击运行。让 WorkBuddy 带调试端口重启，然后自动探选择器、写进 config.json。
#
# 为什么必须重启：--remote-debugging-port 是 Electron 的启动参数，
# 应用跑起来之后没法再补，只能退出重开。重启会中断正在进行的会话，正常。
set -uo pipefail
cd "$(dirname "$0")"

PORT=9223
APP="/Applications/WorkBuddy.app"
PY=".venv/bin/python"

echo "════════════════════════════════════════════════"
echo "  让 WorkBuddy 走 CDP —— 秒级派活，不用人喊"
echo "════════════════════════════════════════════════"
echo
echo "接下来会退出并重启 WorkBuddy。正在跑的那个会话会断，"
echo "重启后新开一个对话继续就好。"
echo
read -r -p "按回车继续（Ctrl+C 取消）… " _

if [ ! -x "$PY" ]; then
  echo "✗ 找不到 $PY，先在 chatroom 目录跑 ./install.sh"
  exit 1
fi

echo
echo "→ [1/4] 退出 WorkBuddy…"
osascript -e 'quit app "WorkBuddy"' >/dev/null 2>&1
for _ in $(seq 1 20); do
  pgrep -f "WorkBuddy.app/Contents/MacOS/WorkBuddy$" >/dev/null || break
  sleep 1
done
if pgrep -f "WorkBuddy.app/Contents/MacOS/WorkBuddy$" >/dev/null; then
  echo "   还没退干净，强制结束"
  pkill -f "WorkBuddy.app/Contents/MacOS/WorkBuddy" >/dev/null 2>&1
  sleep 3
fi

echo "→ [2/4] 带调试端口 $PORT 启动…"
open -a "$APP" --args --remote-debugging-port=$PORT --remote-allow-origins='*'

echo "→ [3/4] 等调试端口就绪…"
ok=""
for _ in $(seq 1 45); do
  if curl -s -m 1 "http://127.0.0.1:$PORT/json/version" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ -z "$ok" ]; then
  echo "✗ 端口 $PORT 没起来。"
  echo "  可能这个版本的 WorkBuddy 屏蔽了调试参数；看下窗口是否正常打开了。"
  echo "  也可以手动试：open -a \"$APP\" --args --remote-debugging-port=$PORT"
  exit 1
fi
echo "   端口已开"

echo "→ [4/4] 探测对话面板并写入配置"
echo "   （如果提示找不到输入框，就在 WorkBuddy 里点开一个对话，脚本会自己继续）"
echo
"$PY" bind_workbuddy_cdp.py --cdp-url "http://127.0.0.1:$PORT"
rc=$?

if [ $rc -eq 0 ]; then
  echo
  echo "════════════════════════════════════════════════"
  echo "  完成。回群里发一条消息，WorkBuddy 会秒回。"
  echo
  echo "  注意：CDP 是往「当前打开的那个对话」里打字，"
  echo "  建议给群里干活单独留一个 WorkBuddy 对话，别和正在聊的混用。"
  echo "════════════════════════════════════════════════"
fi

echo
read -r -p "按回车关闭这个窗口… " _
