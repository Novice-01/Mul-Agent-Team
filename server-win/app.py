"""Agent Room 服务端 —— Windows 版入口。

和 macOS 版共用同一套内核（`../chatroom`，或打包后的 `./core`），
这个文件只负责 Windows 这一层：数据目录、开机自启、无窗口启动、打包。

数据放 `%LOCALAPPDATA%\\AgentRoom`，代码目录可以是只读的：
    config.json          访问口令、端口、成员绑定
    chatroom.db          消息 / 任务 / 事件
    sessions_state.json  每个 agent 续的是哪个 thread
    work/                agent 干活的工作目录
    backups/             面板改配置前的自动备份

用法：
    python app.py               开控制台窗口（顺便把服务拉起来）
    python app.py --headless    只跑服务，不开窗口（开机自启用这个）
    python app.py --browser     用默认浏览器打开，不开原生窗口
    python app.py --no-server   不启动服务，只开窗口连已有的服务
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
# 打包后 __file__ 指向 _internal 里的入口脚本，不是 exe 所在目录；
# 配置和数据要跟着 exe 走，所以冻结时以 sys.executable 为准。
APP_DIR = (Path(sys.executable).resolve().parent
           if getattr(sys, "frozen", False)
           else Path(__file__).resolve().parent)


# ---------------------------------------------------------------- 路径
def core_dir() -> Path:
    """内核在哪。

    三种情况，按优先级：
      1. AGENTROOM_CORE 环境变量（自己指定）
      2. 打包后的临时目录（PyInstaller 的 --add-data 会落在 sys._MEIPASS）
      3. ./core            打包 / sync-core 之后的样子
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
        "  单独拷出来跑：先执行 sync-core.bat 把内核复制到 ./core"
    )


def home_dir() -> Path:
    """数据目录。不放在代码旁边，代码才可能装到只读位置。"""
    override = os.environ.get("AGENTROOM_HOME")
    if override:
        return Path(override).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")
    return Path(local) / APP_NAME


def prepare() -> tuple[Path, Path]:
    core = core_dir()
    home = home_dir()
    (home / "work").mkdir(parents=True, exist_ok=True)

    # 内核认这三个环境变量，指到用户数据目录，不写代码目录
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
    if getattr(sys, "frozen", False):
        # 打包后 sys.executable 是 AgentRoom.exe 自己，再 subprocess 跑
        # init_config.py 等于把整个程序重启一遍（而且参数还不认识），
        # 所以直接在当前进程里调。core 已经在 sys.path 上了。
        import init_config

        argv = sys.argv
        sys.argv = ["init_config.py", "--workdir", str(home / "work")]
        try:
            init_config.main()
        finally:
            sys.argv = argv
    else:
        subprocess.run(
            [sys.executable, str(core / "init_config.py"), "--workdir", str(home / "work")],
            cwd=str(core),
            check=True,
        )


# ---------------------------------------------------------------- 启动
def setup_console(home: Path) -> None:
    """窗口模式（PyInstaller --noconsole）下 sys.stdout 是 None，print 会直接抛异常。

    这个文件里到处是 print，所以启动第一件事就是把它们接进日志文件。
    顺便：双击 exe 的用户看不到控制台，出了问题只能靠这个日志。
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    log = home / "server.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    f = open(log, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = f
    if sys.stderr is None:
        sys.stderr = f


def main() -> None:
    ap = argparse.ArgumentParser(description="Agent Room 服务端（Windows）")
    ap.add_argument("--headless", action="store_true", help="只跑服务，不开窗口")
    ap.add_argument("--browser", action="store_true", help="用默认浏览器打开控制台")
    ap.add_argument("--no-server", action="store_true", help="不启动服务，只开窗口")
    ap.add_argument("--port", type=int, default=0, help="覆盖 config.json 里的端口")
    args = ap.parse_args()

    core, home = prepare()
    setup_console(home)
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
            mode = desktop.show_panel(panel_url)
            if mode == "browser":
                print("（没有可用的窗口内核，已用默认浏览器打开；按 Ctrl+C 停止）")
                while True:
                    time.sleep(1)
            else:
                print(f"窗口已关闭（{mode}）。")
    except KeyboardInterrupt:
        pass
    finally:
        if own_server:
            print("正在停止服务…")
            bg.stop()
    print("已退出。")


def run() -> None:
    """双击 exe 时用这个入口：崩了要弹窗，不能一声不响地消失。"""
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        import traceback

        tb = traceback.format_exc()
        log = home_dir() / "server.log"
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, "a", encoding="utf-8") as f:
                f.write("\n--- 启动失败 ---\n" + tb + "\n")
        except OSError:
            pass
        # 没有控制台的时候，用户唯一能看到的就是这个框
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                0,
                f"启动失败：{tb.strip().splitlines()[-1]}\n\n日志：{log}",
                "Agent Room",
                0x10,
            )
        except Exception:
            pass
        raise


if __name__ == "__main__":
    run()
