"""Agent Room 服务端 —— macOS 版入口。

和 Windows 版共用同一套内核（`../chatroom`，或打包后的 `./core`），
这个文件只负责 macOS 这一层：数据目录、开机自启（launchd）、.app 打包。

数据放 `~/Library/Application Support/AgentRoom`，程序目录可以只读——
这样 `.app` 放进 /Applications 也能正常跑：
    config.json          访问口令、端口、成员绑定
    chatroom.db          消息 / 任务 / 事件
    sessions_state.json  每个 agent 续的是哪个 thread
    work/                agent 干活的工作目录
    backups/             面板改配置前的自动备份

用法：
    python3 app.py              开控制台窗口（顺便把服务拉起来）
    python3 app.py --headless   只跑服务，不开窗口（开机自启用这个）
    python3 app.py --browser    用默认浏览器打开，不开原生窗口
    python3 app.py --no-server  不启动服务，只开窗口连已有的服务
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

APP_NAME = "AgentRoom"
APP_DIR = Path(__file__).resolve().parent


# ---------------------------------------------------------------- 路径
def core_dir() -> Path:
    """内核在哪。

    按优先级：
      1. AGENTROOM_CORE 环境变量（自己指定）
      2. 打包后的临时目录（PyInstaller 的 --add-data 会落在 sys._MEIPASS）
      3. ./core            打包 / sync-core 之后的样子（.app 里就是这里）
      4. ../chatroom       仓库里直接跑
    """
    frozen = getattr(sys, "_MEIPASS", "")
    for cand in (
        os.environ.get("AGENTROOM_CORE"),
        (Path(frozen) / "core") if frozen else None,
        APP_DIR / "core",
        APP_DIR.parent / "chatroom",
    ):
        if cand and (Path(cand) / "server.py").exists():
            return Path(cand).resolve()
    raise SystemExit(
        "找不到内核（server.py）。\n"
        "  仓库里跑：确认 ../chatroom 存在\n"
        "  单独拷出来跑：先执行 ./sync-core.sh 把内核复制到 ./core"
    )


def home_dir() -> Path:
    """数据目录。macOS 的规矩是放 Application Support，别写程序旁边。"""
    override = os.environ.get("AGENTROOM_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / "Library" / "Application Support" / APP_NAME


def prepare() -> tuple[Path, Path]:
    core = core_dir()
    home = home_dir()
    (home / "work").mkdir(parents=True, exist_ok=True)

    # 内核认这三个环境变量，指到用户数据目录，不写程序目录
    os.environ.setdefault("CHATROOM_CONFIG", str(home / "config.json"))
    os.environ.setdefault("CHATROOM_DB", str(home / "chatroom.db"))
    os.environ.setdefault("CHATROOM_STATE", str(home / "sessions_state.json"))

    sys.path.insert(0, str(core))
    return core, home


def ensure_config(core: Path, home: Path) -> None:
    """首次运行自动生成 config.json（随机口令 + 探测空闲端口）。"""
    cfg = Path(os.environ["CHATROOM_CONFIG"])
    if cfg.exists():
        return
    print(f"首次运行，正在生成配置：{cfg}")
    subprocess.run(
        [sys.executable, str(core / "init_config.py"), "--workdir", str(home / "work")],
        cwd=str(core),
        check=True,
    )


# ---------------------------------------------------------------- 启动
def main() -> None:
    ap = argparse.ArgumentParser(description="Agent Room 服务端（macOS）")
    ap.add_argument("--headless", action="store_true", help="只跑服务，不开窗口")
    ap.add_argument("--browser", action="store_true", help="用默认浏览器打开控制台")
    ap.add_argument("--no-server", action="store_true", help="不启动服务，只开窗口")
    ap.add_argument("--port", type=int, default=0, help="覆盖 config.json 里的端口")
    args = ap.parse_args()

    core, home = prepare()
    ensure_config(core, home)

    import desktop  # 内核里的服务托管 + 健康检查，别在这里重写一遍

    cfg = desktop.read_cfg()
    port = args.port or int(cfg.get("port") or 8090)
    token = str(cfg.get("token") or "")
    query = f"?token={token}" if token else ""
    panel_url = f"http://127.0.0.1:{port}/panel{query}"

    bg = desktop.Background()
    own_server = False

    if not args.no_server:
        if desktop.healthy(port):
            print(f"端口 {port} 上已经有服务在跑，直接复用。")
        elif desktop.port_open(port):
            raise SystemExit(f"端口 {port} 被别的程序占着。改 config.json 的 port，或关掉那个程序。")
        else:
            print(f"正在 {port} 端口拉起服务（数据目录 {home}）…")
            bg.start(port)
            own_server = True
            if not desktop.wait_ready(port):
                bg.stop()
                raise SystemExit("服务没起来，看上面的报错。")

    print(f"控制台 : {panel_url}")
    print(f"手机端 : http://<本机 IP>:{port}/{query}")

    try:
        if args.headless:
            print("无窗口模式，Ctrl+C 停止。")
            while True:
                time.sleep(1)
        else:
            use_native = not args.browser
            if use_native:
                try:
                    import webview
                except ImportError:
                    use_native = False
                    print("（没装 pywebview，用浏览器打开；想要原生窗口跑 ./install.sh 的桌面依赖）")

            if use_native:
                webview.create_window(
                    "Agent Room",
                    panel_url,
                    width=1240,
                    height=830,
                    min_size=(980, 660),
                    background_color="#f5f6f8",
                )
                webview.start()
            else:
                webbrowser.open(panel_url)
                print("按 Ctrl+C 停止。")
                while True:
                    time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        if own_server:
            print("正在停止服务…")
            bg.stop()
    print("已退出。")


if __name__ == "__main__":
    main()
