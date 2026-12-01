# -*- mode: python ; coding: utf-8 -*-
"""把 Agent Room 打成一个自包含的 .app。

目标：双击即用，不依赖本机 Python，不联网装依赖。
做到这一点的关键是把内核源码、静态页、以及 fastapi/uvicorn/mcp/pywebview
全部塞进包里，运行时只读 ~/Library/Application Support/AgentRoom 里的数据。

构建前先跑 ./build.sh —— 它会把 chatroom/ 同步成 ./core、把 server-mac/app.py
复制成 ./app_main.py，然后调用本文件。直接对着仓库根跑 PyInstaller 会因为
core/ 不存在而打出一堆 ImportError。
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

BUILD = Path(SPECPATH)
CORE = BUILD / "core"
ROOT = BUILD.parent.parent  # packaging/frozen_mac -> 仓库根

try:
    VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
except OSError:
    VERSION = "0.0.0"

datas = []
binaries = []
hiddenimports = []

# 内核源码 + 静态资源整体放进 core/：
#   1. server-mac/app.py 的 core_dir() 会先看 sys._MEIPASS/core，缺了会直接退出；
#   2. server.py 用 __file__/client 找页面，路径因此自然成立；
#   3. 万一某个模块没被分析器收进 PYZ，还能退回源码加载。
# 代价是包里多一份 .py 源码（约 1MB），换来的是启动路径和仓库里完全一致。
for path in sorted(CORE.rglob("*")):
    if path.is_dir() or "__pycache__" in path.parts or path.suffix == ".pyc":
        continue
    rel = path.parent.relative_to(CORE)
    datas.append((str(path), str(Path("core") / rel)))

hiddenimports += [
    # 内核模块：server 里大量延迟 import，静态分析容易漏
    "server",
    "db",
    "panel_api",
    "desktop",
    "sessions",
    "codex_sessions",
    "md_extract",
    "tailscale_auth",
    "agent_client",
    "init_config",
    "mcp_server",
    "doctor",
    "cdp_bind",
    "bind_session",
    "bind_workbuddy_cdp",
    "drivers",
    "drivers.cdp",
    "drivers.probe",
    "drivers.autodiscover",
]

# 这三个包内部大量动态 import，collect_all 最保险。
# 注意 mcp 的 CLI 子包 import 时强依赖 typer，缺了会让 collect_all 直接崩，
# build.sh 会先检查 typer 在不在。
for pkg in ("uvicorn", "webview", "mcp"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

a = Analysis(
    ["launcher.py"],
    pathex=[str(BUILD), str(CORE)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 桌面端用不到这些，排掉能省几十 MB
    excludes=["tkinter", "matplotlib", "numpy", "PIL", "PyQt5", "PySide2", "pytest"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AgentRoom",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # console=True 会多弹一个终端窗口；日志走 launcher 里的重定向
    console=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="AgentRoom",
)

app = BUNDLE(
    coll,
    name="Agent Room.app",
    icon=None,
    bundle_identifier="com.agentroom.desktop",
    info_plist={
        "CFBundleName": "Agent Room",
        "CFBundleDisplayName": "Agent Room",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
        "LSApplicationCategoryType": "public.app-category.productivity",
        "NSRequiresAquaSystemAppearance": False,
    },
)
