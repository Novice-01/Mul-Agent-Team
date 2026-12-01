"""桌面面板启动器：在这台电脑上开一个原生窗口，里面就是控制台。

做三件事：
  1. 端口已经在监听 → 直接用它，不重复起服务（先跑着 start.bat 也没关系）
  2. 没在跑 → 后台线程里拉起 uvicorn，窗口关掉时一起停
  3. 有 pywebview 就开原生窗口；没装就退回默认浏览器，功能一样

用法：
    python desktop.py                 开窗口
    python desktop.py --browser       强制用浏览器打开
    python desktop.py --port 8090     指定端口（默认读 config.json）
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

CFG_PATH = os.environ.get("CHATROOM_CONFIG") or os.path.join(BASE, "config.json")


def read_cfg() -> dict:
    if not os.path.exists(CFG_PATH):
        print(f"找不到 {CFG_PATH}")
        install = "install.bat" if os.name == "nt" else "./install.sh"
        print(f"先跑 {install} 或 python init_config.py 生成配置。")
        sys.exit(1)
    with open(CFG_PATH, encoding="utf-8") as f:
        return json.load(f)


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def wait_ready(port: int, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if healthy(port):
            return True
        time.sleep(0.3)
    return False


# ---------------------------------------------------------------- 开窗口
def _app_mode_cmd() -> list[str] | None:
    """找一个能用 `--app=` 打开的内核浏览器。

    Windows 10/11 一定有 Edge；macOS / Linux 装了 Chrome 也行。
    `--app=` 开出来的窗口没有地址栏、没有标签页，看着就是个独立程序 ——
    比退回默认浏览器体面得多，而且不用往包里塞 pythonnet。
    """
    cands: list[str] = []
    if sys.platform == "win32":
        # 有的机器上 Edge 主程序叫 msedge.exe，有的叫 "Microsoft Edge.exe"
        # （本地化安装包就是后者），两个都试一遍
        for root in (
            os.environ.get("ProgramFiles(x86)"),
            os.environ.get("ProgramFiles"),
            os.environ.get("LOCALAPPDATA"),
        ):
            if root:
                for sub, exe in (
                    (r"Microsoft\Edge\Application", "msedge.exe"),
                    (r"Microsoft\Edge\Application", "Microsoft Edge.exe"),
                    (r"Google\Chrome\Application", "chrome.exe"),
                ):
                    cands.append(os.path.join(root, sub, exe))
        for name in ("msedge", "chrome", "Microsoft Edge"):
            hit = shutil.which(name)
            if hit:
                cands.append(hit)
    elif sys.platform == "darwin":
        cands += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            hit = shutil.which(name)
            if hit:
                cands.append(hit)

    for c in cands:
        if c and os.path.exists(c):
            return [c]
    return None


def show_panel(url: str, title: str = "Agent Room") -> str:
    """打开控制台窗口，返回实际用的方式：pywebview / app-window / browser。

    三档，能用哪个用哪个：
      1. pywebview —— 真原生窗口（装了才有，Windows 上还要 pythonnet）
      2. Edge/Chrome 的 --app 模式 —— 没有地址栏，窗口关掉进程就结束
      3. 默认浏览器 —— 最后兜底，窗口和进程脱钩，只能 Ctrl+C 停
    第 2 档用的是独立 profile（不退你的浏览器），关窗口 = 进程退出，
    所以「关掉窗口服务跟着停」这件事在第 2 档是成立的。
    """
    try:
        import webview  # noqa: F401
    except ImportError:
        webview = None

    if webview is not None:
        webview.create_window(
            title,
            url,
            width=1240,
            height=830,
            min_size=(980, 660),
            background_color="#f5f6f8",
        )
        webview.start()
        return "pywebview"

    cmd = _app_mode_cmd()
    if cmd:
        profile = os.path.join(tempfile.gettempdir(), "agentroom-panel-profile")
        args = cmd + [
            f"--app={url}",
            "--window-size=1240,830",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        try:
            subprocess.Popen(args).wait()
            return "app-window"
        except OSError:
            pass

    webbrowser.open(url)
    return "browser"


class Background:
    """托管 uvicorn 线程，窗口关闭时能干净地停掉。"""
    def __init__(self) -> None:
        self.server = None
        self.thread: threading.Thread | None = None

    def start(self, port: int) -> None:
        import uvicorn

        from server import app as fastapi_app

        config = uvicorn.Config(fastapi_app, host="0.0.0.0", port=port, log_level="info")
        self.server = uvicorn.Server(config)
        # 关掉 uvicorn 自己的信号处理，主线程要留给窗口
        self.thread = threading.Thread(target=self.server.run, name="uvicorn", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.server:
            self.server.should_exit = True
        if self.thread:
            self.thread.join(timeout=6)


def main() -> None:
    ap = argparse.ArgumentParser(description="Agent Room 桌面面板")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--browser", action="store_true", help="不开原生窗口，用默认浏览器")
    args = ap.parse_args()

    cfg = read_cfg()
    port = args.port or int(cfg.get("port") or 8090)
    token = str(cfg.get("token") or "")
    query = f"?token={token}" if token else ""
    url = f"http://127.0.0.1:{port}/panel{query}"

    bg = Background()
    own_server = False
    if healthy(port):
        print(f"端口 {port} 上已经有服务在跑，直接复用。")
    elif port_open(port):
        print(f"端口 {port} 被别的程序占着，没法起服务。改 config.json 的 port 或关掉那个程序。")
        sys.exit(1)
    else:
        print(f"正在 {port} 端口拉起服务…")
        bg.start(port)
        own_server = True
        if not wait_ready(port):
            print("服务没起来，看一下上面的报错。")
            bg.stop()
            sys.exit(1)

    print(f"控制台 : {url}")

    if args.browser:
        webbrowser.open(url)
        print("按 Ctrl+C 停止。")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    else:
        mode = show_panel(url)
        if mode == "browser":
            print("（没有可用的窗口内核，已用默认浏览器打开；按 Ctrl+C 停止）")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
        else:
            print("窗口已关闭。")

    if own_server:
        print("正在停止服务…")
        bg.stop()
    print("已退出。")


if __name__ == "__main__":
    main()
