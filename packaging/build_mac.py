"""打 macOS 发行包：一个能双击的 `Agent Room.app` + 一键生成 dmg 的脚本。

为什么在 Windows 上也能打：.app 本质是个目录（Info.plist + 启动器 + 资源），
启动器是个 sh 脚本，不需要编译。真正的 .dmg 必须用 macOS 的 hdiutil，
所以这里只做到 tar.gz，附一个 make-dmg.sh，到 Mac 上跑一条命令就有 dmg。

关键点：tar 必须保住可执行位（启动器和 .sh），否则解出来双击没反应。
Windows 上 GNU tar / zip 都不保证，所以用 Python 的 tarfile 显式写 mode。
"""

from __future__ import annotations

import os
import shutil
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAC = ROOT / "server-mac"
CORE_SRC = ROOT / "chatroom"
OUT = ROOT / "dist"
STAGE = OUT / "_mac"
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()

SKIP_DIRS = {"__pycache__", ".venv", "backups", ".git", ".pytest_cache", "node_modules"}
SKIP_FILES = {"config.json", "sessions_state.json"}
SKIP_EXT = {".pyc", ".log", ".db", ".db-wal", ".db-shm"}

LAUNCHER = """#!/bin/sh
# Agent Room 启动器（双击来的就是这里）。
# 第一次运行会把依赖装进 ~/Library/Application Support/AgentRoom，之后秒开。
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
RES="$HERE/../Resources"
HOME_DIR="$HOME/Library/Application Support/AgentRoom"
VENV="$HOME_DIR/venv"
LOG="$HOME/Library/Logs/AgentRoom.log"

mkdir -p "$(dirname "$LOG")" "$HOME_DIR"
say() {
  /usr/bin/osascript -e "display alert \\"Agent Room\\" message \\"$1\\" as critical" >/dev/null 2>&1
}

# Finder 启动时会塞一个 -psn_0_xxxx 参数，argparse 不认，过滤掉
ARGS=""
for a in "$@"; do
  case "$a" in -psn*) ;; *) ARGS="$ARGS $a" ;; esac
done

PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then
  say "需要 Python 3。先在终端执行：xcode-select --install"
  exit 1
fi

if [ ! -x "$VENV/bin/python" ]; then
  echo "--- first run: $(date) ---" >>"$LOG"
  echo "creating venv ..." >>"$LOG"
  "$PY" -m venv "$VENV" >>"$LOG" 2>&1 || { say "创建虚拟环境失败。日志：~/Library/Logs/AgentRoom.log"; exit 1; }
  "$VENV/bin/python" -m pip install --upgrade pip -q >>"$LOG" 2>&1
  echo "installing deps ..." >>"$LOG"
  "$VENV/bin/python" -m pip install -r "$RES/core/requirements.txt" -q >>"$LOG" 2>&1 \
    || { say "装依赖失败（需要联网）。日志：~/Library/Logs/AgentRoom.log"; exit 1; }
  "$VENV/bin/python" -m pip install -r "$RES/core/requirements-desktop.txt" -q >>"$LOG" 2>&1 \
    || echo "pywebview skipped, will use the browser" >>"$LOG"
fi

echo "--- start $(date) ---" >>"$LOG"
cd "$RES" || exit 1
# shellcheck disable=SC2086
exec "$VENV/bin/python" "$RES/app.py" $ARGS >>"$LOG" 2>&1
"""

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Agent Room</string>
  <key>CFBundleDisplayName</key><string>Agent Room</string>
  <key>CFBundleIdentifier</key><string>com.agentroom.server</string>
  <key>CFBundleVersion</key><string>__V__</string>
  <key>CFBundleShortVersionString</key><string>__V__</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>AgentRoom</string>
  <key>CFBundleIconFile</key><string></string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key><true/>
  </dict>
</dict>
</plist>
"""

DMG = """#!/bin/sh
# 在 Mac 上生成正规的 .dmg（一条命令，5 秒）。
# 用法：把这个脚本和 Agent Room.app 放在同一个目录，然后
#   ./make-dmg.sh
# 产物：AgentRoom-__V__-mac.dmg，双击挂载，把 app 拖进「应用程序」即可。
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"

APP="Agent Room.app"
[ -d "$APP" ] || { echo "找不到 $APP"; exit 1; }

# 从网上下载的东西带 quarantine 标记，不打掉会被 Gatekeeper 拦
xattr -cr "$APP" 2>/dev/null || true

rm -rf dmg-root "AgentRoom-__V__-mac.dmg"
mkdir dmg-root
cp -R "$APP" dmg-root/
ln -s /Applications dmg-root/Applications

hdiutil create -volname "Agent Room __V__" -srcfolder dmg-root -ov -format UDZO "AgentRoom-__V__-mac.dmg"
rm -rf dmg-root

echo
echo "已生成：$HERE/AgentRoom-__V__-mac.dmg"
"""

README = """Agent Room __V__ · macOS
=====================

怎么装
------
1. 双击「Agent Room.app」。
2. 第一次打开会自己建虚拟环境、装依赖（约 30MB，要联网，一两分钟）。
   之后每次打开都是一两秒。
3. 如果 macOS 提示「无法打开，因为无法验证开发者」：
     · 右键点 app → 打开 → 再点「打开」，或者
     · 终端执行：xattr -cr "Agent Room.app"
   这个包没有签名（Apple 开发者账号要 99 美元/年），不是有毒。

需要 Python 3
-------------
macOS 自带的 python3 来自 Command Line Tools。没有的话终端执行：
    xcode-select --install

数据在哪
--------
    ~/Library/Application Support/AgentRoom/
        config.json          访问口令、端口、成员绑定
        chatroom.db          消息 / 任务 / 事件
        venv/                依赖
    日志：~/Library/Logs/AgentRoom.log

第一次打开后
------------
控制台窗口里会打印访问地址和口令，也可以用手机 App 扫这个局域网地址：
    http://<这台 Mac 的 IP>:8090

要做 dmg
--------
在 Mac 上，把 make-dmg.sh 和 app 放同一个目录，执行 ./make-dmg.sh。
dmg 只能在 macOS 上生成（hdiutil），Windows 上做不到。
"""


def keep(p: Path) -> bool:
    if p.name in SKIP_FILES or p.suffix in SKIP_EXT:
        return False
    return not any(part in SKIP_DIRS for part in p.parts)


def copy_tree(src: Path, dst: Path) -> None:
    for item in src.rglob("*"):
        if item.is_dir() or not keep(item.relative_to(src)):
            continue
        target = dst / item.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)


def build() -> Path:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    app = STAGE / "Agent Room.app"
    macos = app / "Contents" / "MacOS"
    res = app / "Contents" / "Resources"
    macos.mkdir(parents=True)
    res.mkdir(parents=True)

    (app / "Contents" / "Info.plist").write_text(PLIST.replace("__V__", VERSION), encoding="utf-8")
    launcher = macos / "AgentRoom"
    launcher.write_text(LAUNCHER, encoding="utf-8", newline="\n")
    os.chmod(launcher, 0o755)

    shutil.copy2(MAC / "app.py", res / "app.py")
    copy_tree(CORE_SRC, res / "core")
    # 不往 .app 里放 install.sh / start.sh：它们会在自己的目录建 .venv，
    # 而 .app 装到 /Applications 之后是只读的，装了也是白装。
    # 依赖由启动器装到 ~/Library/Application Support/AgentRoom/venv。

    (STAGE / "make-dmg.sh").write_text(DMG.replace("__V__", VERSION), encoding="utf-8", newline="\n")
    os.chmod(STAGE / "make-dmg.sh", 0o755)
    (STAGE / "README-安装.txt").write_text(README.replace("__V__", VERSION), encoding="utf-8", newline="\n")

    OUT.mkdir(exist_ok=True)
    tar_path = OUT / f"AgentRoom-{VERSION}-mac.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tar:
        for item in sorted(STAGE.rglob("*")):
            arc = item.relative_to(STAGE)
            info = tar.gettarinfo(str(item), arcname=str(arc))
            if item.is_dir():
                info.mode = 0o755
                tar.addfile(info)
                continue
            # 脚本必须可执行；其余按 644 存，免得在 Mac 上变成奇怪权限
            info.mode = 0o755 if (item.suffix == ".sh" or item.name == "AgentRoom") else 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            with open(item, "rb") as f:
                tar.addfile(info, f)
    return tar_path


if __name__ == "__main__":
    path = build()
    size = path.stat().st_size / 1024 / 1024
    print(f"已生成 {path}  ({size:.1f} MB)")
    sys.exit(0)
