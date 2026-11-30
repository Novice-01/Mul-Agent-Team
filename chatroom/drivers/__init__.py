"""驱动层公共小工具。"""

from __future__ import annotations

import os
import shutil

# 各平台常见的 Chrome / Chromium 安装位置。自测脚本要用一个真浏览器跑
# CDP，写死 Windows 路径会让 Mac / Linux 上直接跑不起来。
_CANDIDATES = [
    os.environ.get("CHROME"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expanduser("~/AppData/Local/Google/Chrome/Application/chrome.exe"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
]


def find_chrome() -> str:
    """返回可用的浏览器可执行文件路径，找不到返回空串。"""
    for path in _CANDIDATES:
        if path and os.path.exists(path):
            return path
    for name in ("google-chrome", "chrome", "chromium", "chromium-browser", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return ""
