"""环境自检。装完或启动异常时先跑这个。

    python doctor.py
"""

from __future__ import annotations

import importlib
import importlib.metadata as md
import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CFG = os.environ.get("CHATROOM_CONFIG") or os.path.join(BASE, "config.json")
DB = os.environ.get("CHATROOM_DB") or os.path.join(BASE, "chatroom.db")

OK, BAD, WARN = "✓", "✗", "!"
results: list[tuple[str, str, str]] = []


def add(level: str, name: str, detail: str = "") -> None:
    results.append((level, name, detail))


def check_python() -> None:
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    if v >= (3, 10):
        add(OK, "Python 版本", ver)
    else:
        add(BAD, "Python 版本", f"{ver}（需要 3.10 以上）")


def check_imports() -> None:
    for mod, label in [("fastapi", "FastAPI"), ("uvicorn", "Uvicorn"),
                       ("websockets", "websockets"), ("mcp", "MCP SDK")]:
        try:
            importlib.import_module(mod)
            try:
                ver = md.version(mod if mod != "mcp" else "mcp")
            except Exception:
                ver = ""
            add(OK, f"依赖 {label}", ver)
        except Exception:
            install = "install.bat" if os.name == "nt" else "install.sh"
            add(BAD, f"依赖 {label}", f"未安装，跑 {install} 或 pip install -r requirements.txt")


def check_config() -> dict | None:
    if not os.path.exists(CFG):
        install = "install.bat" if os.name == "nt" else "./install.sh"
        add(BAD, "config.json", f"不存在，先跑 {install} 或 python init_config.py")
        return None
    try:
        with open(CFG, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as exc:
        add(BAD, "config.json", f"解析失败：{exc}")
        return None

    token = str(cfg.get("token") or "")
    if len(token) >= 16 and "换" not in token:
        add(OK, "访问口令", f"{len(token)} 位")
    elif not token:
        add(BAD, "访问口令", "为空，谁都能进")
    else:
        add(WARN, "访问口令", f"太短或还是模板值（{len(token)} 位），建议 32 位随机串")

    wd = cfg.get("workdir") or ""
    if wd and os.path.isdir(wd):
        add(OK, "工作目录", wd)
    else:
        add(WARN, "工作目录", f"{wd or '(空)'} 不存在，agent 会在错误的目录里干活")
    return cfg


def _serving(port: int) -> bool:
    """这个端口上跑的是不是本服务（健康端点能通就是）。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def check_port(cfg: dict, own_port: int | None = None) -> None:
    port = int(cfg.get("port") or 8090)
    # 服务已经在跑的时候绑不上端口是正常的，不能报成「被占用」让人去改配置。
    # 命令行跑 doctor.py 时没有 own_port，所以还要探一下健康端点。
    if (own_port and port == int(own_port)) or _serving(port):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1.5)
            try:
                s.connect(("127.0.0.1", port))
                add(OK, f"端口 {port}", "本服务正在监听")
                return
            except OSError:
                add(BAD, f"端口 {port}", "配置里是这个端口，但本机连不上，服务可能没起来")
                return
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
            add(OK, f"端口 {port}", "空闲")
        except OSError as exc:
            add(BAD, f"端口 {port}", f"被占用或系统保留（{exc.errno}），改 config.json 的 port")


def check_desktop() -> None:
    """桌面窗口是可选的：没装就退回浏览器打开，不影响服务。"""
    try:
        import webview
        ver = getattr(webview, "__version__", "")
        add(OK, "桌面窗口 pywebview", ver or "已安装")
    except Exception:
        add(WARN, "桌面窗口 pywebview",
            "未安装 → 面板仍可用浏览器打开；要原生窗口就跑 pip install -r requirements-desktop.txt")


def check_db() -> None:
    path = DB
    try:
        with open(path, "a", encoding="utf-8"):
            pass
        add(OK, "数据库可写", os.path.basename(path))
    except Exception as exc:
        add(BAD, "数据库可写", str(exc))


def check_codex(cfg: dict) -> None:
    tpl = cfg.get("codex_cmd") or ["codex"]
    exe = tpl[0]
    cdp = (cfg.get("session_mode") or {}).get("codex") == "cdp"
    if os.path.isabs(exe):
        if os.path.exists(exe):
            add(OK, "Codex 命令", exe)
        elif cdp:
            # 走 CDP 时不拉子进程，命令行在不在都不影响派活，不必报错。
            add(OK, "Codex 命令", f"{exe} 不存在，但当前走 CDP，不需要它")
        else:
            add(BAD, "Codex 命令", f"{exe} 不存在")
        return
    path = shutil.which(exe)
    if path:
        add(OK, "Codex 命令", path)
    elif cdp:
        add(OK, "Codex 命令", "PATH 里没有 codex，但当前走 CDP，不需要它")
    else:
        add(WARN, "Codex 命令", "PATH 里没找到 codex；codex_cmd 第一项可改成绝对路径")


def probe_cdp(url: str, label: str) -> None:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/json", timeout=2) as r:
            pages = json.loads(r.read().decode("utf-8"))
        add(OK, f"{label} 调试端口", f"{len(pages)} 个页面")
    except Exception:
        add(WARN, f"{label} 调试端口",
            f"{url} 连不上 → 先完全退出该应用，再用 --remote-debugging-port 重新启动")


def _mode_of(agent_id: str, cfg: dict) -> str:
    """和 sessions.mode_of 同一个判断。

    自检说「通道 X」而派活走通道 Y 是最坑的一种不一致——两边都「有道理」，
    只有结果不对。所以这里直接复用运行期的判定，不再自己读 session_mode。
    """
    try:
        import sessions
        return sessions.mode_of(agent_id, cfg)
    except Exception:
        return (cfg.get("session_mode") or {}).get(agent_id) or ""


def check_codex_queue(cfg: dict) -> None:
    """投递通道的两条硬前提：app-server 活着、那条会话的文件还在。

    这两条任意一条不成立，症状都是「消息发出去了但没人接」，而界面只说
    「执行中」——不在这两项里提前喊一声，排查会很痛苦。
    """
    mode = _mode_of("codex", cfg)
    if mode == "app-server":
        # 双向通道：不查队列、不等桌面版接手。这里不做真探测——自检会被
        # 频繁跑，起一个 app-server 太贵；真正「起不起得来」在接管和派活时
        # 当场验证（codex_app_server.verify），失败会直接报错，不会静默降级。
        import codex_app_server
        exe = codex_app_server.cmd_of(cfg)
        if os.path.isabs(exe[0]) and not os.path.exists(exe[0]):
            add(BAD, "Codex 通道（双向）", f"找不到 {exe[0]}，派活会失败")
        else:
            add(OK, "Codex 通道（双向）",
                "能接住选择题/审批；起不来时接管与派活会当场报错")
        return
    if mode != "queue":
        return
    exe = (cfg.get("codex_cmd") or ["codex"])[0]
    try:
        out = subprocess.run([exe, "app-server", "daemon", "version"],
                             capture_output=True, text=True, timeout=20)
        blob = (out.stdout or "") + (out.stderr or "")
        if out.returncode == 0 and "Error:" not in blob and '"' in blob:
            add(OK, "Codex app-server", "在跑（投递有人接）")
        else:
            add(WARN, "Codex app-server",
                "没在跑 → 打开 Codex 桌面版，或手动 codex app-server daemon start")
    except Exception as exc:
        add(WARN, "Codex app-server", f"查不了：{exc}")

    tid = str(((cfg.get("sessions") or {}).get("codex") or {}).get("id") or "").strip()
    if not tid:
        add(WARN, "Codex 会话", "投递通道必须绑 thread id，否则第一条只能新开会话")
        return
    try:
        from drivers import rollout
        path = rollout.find(tid)
        if path:
            add(OK, "Codex 会话文件", f"rollout 找得到（{os.path.basename(path)}）")
        else:
            add(BAD, "Codex 会话文件", f"按 {tid} 找不到 rollout → 这个 id 过期了")

        # 队列残留和写锁：这两样决定「发出去会不会卡住」，界面上看不出来
        left = rollout.pending(tid)
        if left:
            add(WARN, "Codex 队列", f"有 {left} 条还挂着没被接手（下次投递前会自动清掉）")
        else:
            add(OK, "Codex 队列", "没有积压")
        owner = rollout.lock_owner(tid)
        if owner:
            add(WARN, "Codex 写锁", f"在「{owner}」手里 → 发消息前把那条会话切走更稳")
        else:
            add(OK, "Codex 写锁", "目前没有别的进程在写这条会话")
    except Exception as exc:
        add(WARN, "Codex 会话文件", f"读不了：{exc}")


def check_antigravity_hub(cfg: dict) -> None:
    """hub 通道的前提只有两条：桌面版开着（daemon 文件在）、绑了一条真会话。

    这两条都不需要重启应用，所以这里查的就是「现在能不能派活」——
    不像 cdp，还要先确认人家是不是带参数重开的。
    """
    if _mode_of("antigravity", cfg) != "hub":
        return
    try:
        import sessions
        ep = sessions.hub_endpoint()
    except Exception as exc:
        add(WARN, "Antigravity 接口", f"查不了：{exc}")
        return
    if not ep:
        add(WARN, "Antigravity 接口",
            "没找到 daemon/hub_*.json → 桌面版没开着；打开就行，不用加启动参数")
        return
    add(OK, "Antigravity 接口", f"在（{ep[0]}，无需调试端口）")
    cid = str(((cfg.get("sessions") or {}).get("antigravity") or {}).get("id") or "").strip()
    if not cid:
        add(WARN, "Antigravity 会话", "hub 通道必须绑一条会话，否则不知道投给谁")
        return
    try:
        rows = sessions.hub_conversations()
    except Exception as exc:
        add(BAD, "Antigravity 会话", f"列不出会话：{exc}")
        return
    hit = next((r for r in rows if r.get("id") == cid), None)
    if not hit:
        add(BAD, "Antigravity 会话", f"绑的 {cid[:8]}… 不在现有会话里 → 它被删了，重新接管一次")
        return
    run = "正在跑" if hit.get("run") == "RUN_STATE_RUNNING" else "闲着"
    add(OK, "Antigravity 会话", f"「{hit.get('title') or cid[:8]}」在，{run}")


def check_drivers(cfg: dict) -> None:
    drivers = cfg.get("drivers") or {}
    for aid, label in [("antigravity", "Antigravity"), ("workbuddy", "WorkBuddy"),
                       ("codex", "Codex")]:
        # 认运行期的判定，不认配置里写的字面值：codex 的 cdp 会被改判成投递，
        # 这里再去探一个明知打不开的调试端口只会刷一堆假故障。
        if _mode_of(aid, cfg) != "cdp":
            continue
        url = (drivers.get(aid) or {}).get("cdp_url")
        if not url:
            add(BAD, f"{label} 驱动", "session_mode 是 cdp 但没配 drivers.cdp_url")
            continue
        probe_cdp(url, label)
        d = drivers.get(aid) or {}
        for key in ("input", "send"):
            v = str(d.get(key) or "")
            if not v or v.startswith("<"):
                add(WARN, f"{label} 选择器 {key}",
                    "还没填 → 跑 python drivers/autodiscover.py --write 自动填")


def main() -> None:
    check_python()
    check_imports()
    check_desktop()
    cfg = check_config()
    if cfg:
        check_port(cfg)
        check_db()
        check_codex(cfg)
        check_codex_queue(cfg)
        check_antigravity_hub(cfg)
        check_drivers(cfg)

    def w(text: str) -> int:
        return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)

    width = max((w(n) for _, n, _ in results), default=10)
    print()
    for level, name, detail in results:
        pad = " " * max(1, width - w(name) + 2)
        print(f"  {level} {name}{pad}{detail}")

    bad = sum(1 for l, _, _ in results if l == BAD)
    warn = sum(1 for l, _, _ in results if l == WARN)
    print()
    if bad:
        print(f"有 {bad} 项必须修，{warn} 项建议看。修完再跑一次。")
        sys.exit(1)
    elif warn:
        print(f"可以启动，但有 {warn} 项建议处理。")
    else:
        launch = "start.bat" if os.name == "nt" else "./start.sh"
        print(f"全部正常，跑 {launch} 即可。")


if __name__ == "__main__":
    main()
