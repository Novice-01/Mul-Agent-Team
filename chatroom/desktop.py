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
import socket
import sys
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

    use_native = not args.browser
    if use_native:
        try:
            import webview
        except ImportError:
            use_native = False
            print("（没有 pywebview，用浏览器打开；想要原生窗口跑 pip install -r requirements-desktop.txt）")

    if use_native:
        webview.create_window(
            "Agent Room 控制台",
            url,
            width=1240,
            height=830,
            min_size=(980, 660),
            background_color="#f5f6f8",
        )
        # 窗口关掉之后 webview.start() 才返回，这时再收服务
        webview.start()
    else:
        webbrowser.open(url)
        print("按 Ctrl+C 停止。")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass

    if own_server:
        print("正在停止服务…")
        bg.stop()
    print("已退出。")


if __name__ == "__main__":
    main()
