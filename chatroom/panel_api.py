"""桌面面板的后端接口。

面板和手机端是同一个服务，但权限完全不同：面板能改 config.json，而
config.json 里的 codex_cmd 就是一条要执行的命令——改它等于能在这台机器上
跑任意命令。所以面板接口比手机端严一档，必须同时满足：

  1. 来源是 loopback（127.0.0.1 / ::1）。隧道把 8090 捅到公网之后，
     手机走的是 100.x 的地址，进不了这些接口。
  2. token 正确（和手机端同一套）。

路由挂在 /api/panel 下。server.py 用 configure() 注入运行期对象后 include，
这样不用反向 import server，避免循环依赖。
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import subprocess
import time
import urllib.request
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request

from drivers.autodiscover import merge_driver
from drivers.profiles import sanitize_draft

router = APIRouter(prefix="/api/panel")

_ctx: dict = {}

LOOPBACK = {"127.0.0.1", "::1", "localhost"}

# 各成员可选的通道。queue 是「投递到一条活着的会话」，只有 codex 提供入口。
MODES_ALLOWED = ("duplex", "cooperative", "cdp", "queue", "hub")


def _detect_version() -> str:
    """读真实版本号。

    以前这里是写死的 "1.1.1"，从 1.1.1 之后面板上的版本就再没对过：概览右上角
    一直显示 v1.1.1，跟实际装着的 2.6.x 差着十几个版本，排查时非常误导人。
    打包会把仓库根的 VERSION 拷进 core/，所以运行时优先读它，开发态退回上一级。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (
        os.environ.get("AGENTROOM_VERSION", ""),
        os.path.join(here, "VERSION"),
        os.path.join(here, os.pardir, "VERSION"),
    ):
        if not cand:
            continue
        try:
            with open(cand, encoding="utf-8") as f:
                v = f.read().strip()
            if v:
                return v
        except OSError:
            continue
    return "0.0.0"


VERSION = _detect_version()


def configure(**kw) -> None:
    """由 server.py 注入：db / cfg_path / base / auth / apply_config / dispatch / live_cfg / sessions / logs / started_at"""
    _ctx.update(kw)


# ---------------------------------------------------------------- 守卫
def _host(request: Request) -> str:
    return (request.client.host if request.client else "") or ""


def guard(request: Request) -> None:
    host = _host(request)
    if host not in LOOPBACK:
        raise HTTPException(
            status_code=403,
            detail=f"面板只能在服务端本机打开（当前来源 {host or '未知'}）",
        )
    _ctx["auth"](request)


# ---------------------------------------------------------------- 配置读写
def _cfg_path() -> str:
    return _ctx["cfg_path"]


def _read_cfg() -> dict:
    with open(_cfg_path(), encoding="utf-8") as f:
        return json.load(f)


def validate(cfg: dict) -> list[str]:
    """只挡会让服务起不来的错误，不追求大而全。"""
    errs: list[str] = []
    if not isinstance(cfg, dict):
        return ["顶层必须是 JSON 对象"]

    token = cfg.get("token")
    if not isinstance(token, str):
        errs.append("token 必须是字符串")
    elif not token:
        errs.append("token 不能为空（为空等于谁都能进）")

    port = cfg.get("port")
    if not isinstance(port, int) or isinstance(port, bool):
        errs.append("port 必须是整数")
    elif not (1 <= port <= 65535):
        errs.append("port 必须在 1–65535 之间")

    cmd = cfg.get("codex_cmd")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
        errs.append("codex_cmd 必须是非空字符串数组，例如 [\"codex\", \"exec\", \"{prompt}\"]")

    modes = cfg.get("session_mode")
    if modes is not None:
        if not isinstance(modes, dict):
            errs.append("session_mode 必须是对象")
        else:
            for aid, mode in modes.items():
                if mode not in MODES_ALLOWED:
                    errs.append(f"session_mode.{aid} 只能是 "
                                + " / ".join(MODES_ALLOWED))

    sched = cfg.get("scheduler")
    if sched is not None:
        if not isinstance(sched, dict):
            errs.append("scheduler 必须是对象")
        else:
            for k in ("tick", "nudge_after", "reassign_after", "offline_after", "stale_after"):
                v = sched.get(k)
                if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
                    errs.append(f"scheduler.{k} 必须是非负整数")

    return errs


def _backup_dir() -> str:
    """备份放在 config.json 旁边，而不是代码目录——换配置跑测试时不会污染仓库。"""
    return os.path.join(os.path.dirname(_cfg_path()) or _ctx["base"], "backups")


def _backup() -> str:
    """配置每次改动前留一份，出问题能翻回去。"""
    base = _backup_dir()
    os.makedirs(base, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(base, f"config-{stamp}.json")
    try:
        shutil.copy2(_cfg_path(), dest)
    except Exception:
        return ""
    olds = sorted(f for f in os.listdir(base) if f.startswith("config-") and f.endswith(".json"))
    for f in olds[:-10]:                       # 只留最近 10 份
        try:
            os.remove(os.path.join(base, f))
        except OSError:
            pass
    return dest


def _save(cfg: dict) -> str:
    errs = validate(cfg)
    if errs:
        raise HTTPException(400, "；".join(errs))
    backup = _backup()
    tmp = _cfg_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _cfg_path())              # 原子替换，避免半截文件
    _ctx["apply_config"](cfg)
    return backup


# ---------------------------------------------------------------- 概览
def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def _db_path() -> str:
    return getattr(_ctx["db"], "DB_PATH", os.path.join(_ctx["base"], "chatroom.db"))


def _codex_queue_state(cfg: dict) -> dict:
    """投递通道现在的处境，一句话讲清「能不能发、为什么不能」。

    这些判断以前留给用户记（「先切走那个会话」「daemon 别停」），记不住就
    只看到「执行中」。放到概览里，面板和手机端能直接显示当前状态。
    """
    # 用 mode_of 而不是照抄配置：配置写 queue，实际可能已经走 app-server
    # （能双向就双向，见 sessions.mode_of）。照抄会让概览说「投递、等桌面版接手」，
    # 而实际跑的是另一条通道——正是那种「对着假状态排查」的坑。
    import sessions as _sessions
    mode = _sessions.mode_of("codex", cfg)
    tid = str(((cfg.get("sessions") or {}).get("codex") or {}).get("id") or "").strip()
    state = {"enabled": mode in ("queue", "app-server"), "mode": mode or "", "thread": tid,
             "pending": 0, "locked": False, "owner": "", "hint": ""}
    if mode == "app-server":
        state["hint"] = ("双向：它要你选/要你点头会直接送到手机，答了它接着做"
                         "（房间里给它单开一条线程，不占你桌面版那条）")
        return state
    if mode != "queue":
        fallback = getattr(_sessions, "CODEX_FALLBACK_WHY", "")
        if fallback and (cfg.get("session_mode") or {}).get("codex") in ("queue", "duplex", None):
            state["hint"] = f"双向通道没起来（{fallback}），这轮只能投递——选择题得你上电脑点"
        return state
    try:
        from drivers import rollout
    except Exception:
        state["hint"] = "读不到 drivers.rollout，投递式通道的诊断不可用"
        return state
    if not tid:
        state["hint"] = "还没绑会话：第一条消息会新开一条，之后才能进你桌面版的会话"
        return state
    try:
        state["pending"] = rollout.pending(tid)
        state["locked"] = rollout.locked(tid)
        if state["locked"]:
            state["owner"] = rollout.lock_owner(tid)
    except Exception:
        state["hint"] = "查队列/写锁时出错，进「自检」看细节"
        return state

    if state["pending"]:
        state["hint"] = (f"有 {state['pending']} 条消息还挂在 codex 队列里没被接手——"
                         f"打开 Codex 桌面版，或在自检里把 app-server 拉起来")
    elif state["owner"] == "Codex 桌面版":
        state["hint"] = ("Codex 桌面版正占着这条会话的写锁；发消息前把它切走（点回项目列表）更稳。"
                         "占着也不是一定失败，只是可能要等一下")
    else:
        state["hint"] = "可以发：消息会直接进 Codex 桌面版那条会话"
    if (cfg.get("session_mode") or {}).get("codex") == "cdp":
        state["hint"] = ("配置里还写着 CDP——Codex 桌面版不允许调试端口，这条走不通，"
                         "已按投递处理；点「一键接管」把配置改回来")
    return state


def _warnings(cfg: dict, sessions: dict) -> list[dict]:
    out: list[dict] = []

    token = str(cfg.get("token") or "")
    if not token:
        out.append({"level": "bad", "text": "没有设置 token，任何拿到地址的人都能发指令"})
    elif len(token) < 16:
        out.append({"level": "warn", "text": f"token 只有 {len(token)} 位，建议 32 位随机串"})

    wd = cfg.get("workdir") or ""
    if wd and not os.path.isdir(wd):
        out.append({"level": "bad", "text": f"工作目录不存在：{wd}，agent 会在错误的位置干活"})

    # 启动日志里在喊的这条，概览的「需要注意」也应该喊：auth 放给了 tailnet
    # 却没写名单，等于同一个 tailnet 里任何人（包括别人的设备）都能下指令。
    auth = cfg.get("auth") or {}
    amode = str(auth.get("mode") or "token")
    allowed = [str(x).strip() for x in (auth.get("allowed_users") or []) if str(x).strip()]
    if amode in ("tailscale", "both") and not allowed:
        out.append({"level": "warn", "text":
                    f"auth.mode={amode} 但 allowed_users 是空的 —— tailnet 里任何成员都能控制这台机器，"
                    f"建议填上自己的邮箱"})

    drivers = cfg.get("drivers") or {}
    for aid in ("antigravity", "workbuddy"):
        if sessions.get(aid) == "cdp":
            d = drivers.get(aid) or {}
            if not d.get("cdp_url"):
                out.append({"level": "bad", "text": f"{aid} 走 cdp 但没配 cdp_url"})
            elif str(d.get("input") or "").startswith("<") or not d.get("input"):
                out.append({"level": "warn", "text": f"{aid} 的 input 选择器还没填，跑一次自动发现"})

    try:
        import webview  # noqa: F401
    except Exception:
        out.append({"level": "warn", "text": "没装 pywebview，桌面窗口开不起来（面板仍可用浏览器打开）"})

    db_path = _db_path()
    if _size(db_path) > 50 * 1024 * 1024:
        out.append({"level": "warn", "text": f"数据库已 {_human(_size(db_path))}，可以清理一下旧事件"})

    return out


@router.get("/overview")
async def overview(request: Request):
    guard(request)
    cfg = _ctx["live_cfg"]()
    sessions = _ctx["sessions"]()
    dbm = _ctx["db"]
    port = int(cfg.get("port") or 8090)
    token = str(cfg.get("token") or "")
    db_path = _db_path()

    # 「一键接管」只写 drivers，从来不动 config.sessions；所以只要配置被备份还原过、
    # 或者接管发生在「补 label」那段代码之前，状态表里就是空的。概览这时只能退到
    # 「CDP 通道已接管」，用户看到的是「明明绑上了却不像绑了」。
    # 这里按事实自己补一条显示名：通道已经是 cdp、端口也在，就写「<名字> · CDP <端口>」。
    # 只补空值、只写状态表——不碰 config.json，免得热重载把内存里的配置搅乱。
    agents = dbm.agents()
    drv_cfg = cfg.get("drivers") or {}
    for a in agents:
        if (a.get("session_label") or "").strip():
            continue
        aid = str(a.get("id") or "")
        mode = sessions.get(aid) or ""
        # Antigravity 的 hub 通道同理：接管已经写进 config.sessions，但手改配置或
        # 还原备份之后这里可能是空的，界面上就变成「未绑定会话」。补一个不会错的
        # 名字，比空着强。
        if mode == "hub":
            label = f"{a.get('name') or aid} · 本地接口"
            a["session_label"] = label
            try:
                dbm.set_agent(aid, session_label=label)
            except Exception:
                pass
            continue
        if mode != "cdp":
            continue
        url = str((drv_cfg.get(a.get("id")) or {}).get("cdp_url") or "").rstrip("/")
        tail = url.rsplit(":", 1)[-1]
        if not tail.isdigit():
            continue
        label = f"{a.get('name') or a.get('id')} · CDP {tail}"
        a["session_label"] = label
        try:
            dbm.set_agent(str(a.get("id")), session_label=label)
        except Exception:      # 补个显示名而已，别把整个概览拖垮
            pass

    return {
        "ok": True,
        "version": VERSION,
        "server": {
            "host": platform.node(),
            "os": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "pid": os.getpid(),
            "port": port,
            "started_at": _ctx["started_at"],
            "uptime": int(time.time() - _ctx["started_at"]),
            "base": _ctx["base"],
            "db_path": db_path,
            "db_size": _size(db_path),
            "db_human": _human(_size(db_path)),
            # 网页聊天页已经删了，`/` 只回一句「请用 App」。本机这一栏
            # 要给的地址就是控制台自己的，别再给人一个打开只有 JSON 的链接。
            "url_local": f"http://127.0.0.1:{port}/panel?token={token}",
        },
        "config": {
            "token": token,
            "workdir": cfg.get("workdir") or "",
            "timeout": cfg.get("timeout"),
            "require_approval": bool(cfg.get("require_approval", True)),
            "codex_cmd": cfg.get("codex_cmd") or [],
            "scheduler": cfg.get("scheduler") or {},
            "session_mode": cfg.get("session_mode") or {},
            "sessions": cfg.get("sessions") or {},
            "drivers": cfg.get("drivers") or {},
            # 派活前缀由服务端决定；这里回显只是为了让人一眼看到当前是哪种
            "room_context": str(cfg.get("room_context") or "off"),
        },
        "sessions": sessions,
        "agents": agents,
        "codex_queue": _codex_queue_state(cfg),
        "stats": dbm.stats(),
        "task_counts": dbm.task_counts(),
        "warnings": _warnings(cfg, sessions),
    }


# ---------------------------------------------------------------- 配置
@router.get("/config")
async def get_config(request: Request):
    guard(request)
    cfg = _read_cfg()
    return {"ok": True, "path": _cfg_path(), "config": cfg}


@router.post("/config")
async def put_config(request: Request):
    guard(request)
    body = await request.json()
    raw = body.get("json")
    if raw is None:
        raise HTTPException(400, "缺少 json 字段")
    if isinstance(raw, dict):
        cfg = raw
    else:
        try:
            cfg = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(400, f"JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列 {exc.msg}")

    before = _ctx["live_cfg"]()
    old_port, old_token = int(before.get("port") or 0), str(before.get("token") or "")
    backup = _save(cfg)

    port = int(cfg.get("port") or 8090)
    token = str(cfg.get("token") or "")
    return {
        "ok": True,
        "backup": backup,
        "restart_required": port != old_port,
        "token_changed": token != old_token,
        "note": (f"端口从 {old_port} 改成 {port}，需要重启服务端才生效" if port != old_port else "已生效"),
    }


@router.post("/reload")
async def reload_config(request: Request):
    """外部改完 config.json（比如跑了 autodiscover.py）后，让服务端重新读一次。"""
    guard(request)
    cfg = _read_cfg()
    errs = validate(cfg)
    if errs:
        raise HTTPException(400, "；".join(errs))
    _ctx["apply_config"](cfg)
    return {"ok": True, "note": "配置已重新载入，端口改动仍需重启"}


# ---------------------------------------------------------------- 会话绑定
@router.post("/sessions")
async def put_sessions(request: Request):
    guard(request)
    body = await request.json()
    cfg = _read_cfg()

    if "session_mode" in body:
        modes = dict(cfg.get("session_mode") or {})
        for aid, mode in (body["session_mode"] or {}).items():
            if aid not in ("codex", "workbuddy", "antigravity"):
                raise HTTPException(400, f"未知成员 {aid}")
            if mode not in MODES_ALLOWED:
                raise HTTPException(400, f"{aid} 的模式只能是 " + " / ".join(MODES_ALLOWED))
            # queue（投递）是 codex 独有的：它靠 codex queue 把消息塞进一条活会话，
            # 别家没有这个入口，配上去只会在派活时才发现不通。
            if mode == "queue" and aid != "codex":
                raise HTTPException(400, f"{aid} 不支持投递通道（只有 codex 有）")
            # cdp 对 codex 是死路：桌面版 allowDevtools=false，调试端口只在启动
            # 瞬间开一下就关，探不到页面。写进配置只会让人以为「配好了但不通」。
            if mode == "cdp" and aid == "codex":
                raise HTTPException(400, "codex 不能走 CDP（桌面版不允许调试端口），用「投递」")
            # hub 是 Antigravity 自己的本地接口，别家没有；写上去等于永远派不出去。
            if mode == "hub" and aid != "antigravity":
                raise HTTPException(400, f"{aid} 没有本地接口通道（只有 Antigravity 有）")
            modes[aid] = mode
        cfg["session_mode"] = modes

    if "sessions" in body:
        sess = dict(cfg.get("sessions") or {})
        for aid, spec in (body["sessions"] or {}).items():
            if aid not in ("codex", "workbuddy", "antigravity"):
                raise HTTPException(400, f"未知成员 {aid}")
            clean = {}
            for k in ("id", "label", "expect_title", "title"):
                v = (spec or {}).get(k)
                if v is not None and str(v).strip():
                    clean[k] = str(v).strip()
            if clean:
                sess[aid] = clean
            else:
                sess.pop(aid, None)
        cfg["sessions"] = sess

    backup = _save(cfg)

    # 绑定变了，状态表里的"所属会话"也要跟着变，手机端成员面板才显示对
    dbm = _ctx["db"]
    sess = cfg.get("sessions") or {}
    for aid in ("codex", "workbuddy", "antigravity"):
        spec = sess.get(aid) or {}
        label = spec.get("label") or spec.get("expect_title") or ""
        dbm.set_agent(aid, session_label=label)

    return {"ok": True, "backup": backup, "sessions": sess,
            "session_mode": cfg.get("session_mode") or {}}


# ---------------------------------------------------------------- 自检 / 探测
@router.post("/doctor")
async def doctor(request: Request):
    guard(request)
    import importlib

    import doctor as doc

    importlib.reload(doc)                     # 清掉上一次累积的 results
    cfg = _ctx["live_cfg"]()
    try:
        doc.check_python()
        doc.check_imports()
        doc.check_desktop()
        loaded = doc.check_config()
        if loaded:
            doc.check_port(loaded, own_port=int(cfg.get("port") or 0))
            doc.check_db()
            doc.check_codex(loaded)
            doc.check_drivers(loaded)
            doc.check_codex_queue(loaded)
    except Exception as exc:                  # 自检自己挂了也要有输出
        doc.add("x", "自检异常", str(exc))

    # doctor 的 BAD 是 "✗"，不是 "x"。之前按 "x" 数，导致自检永远报
    # 「必须修 0 项」——明明有 ✗ 也显示全部通过，比不显示还糟。
    bad = sum(1 for lvl, _, _ in doc.results if lvl == doc.BAD)
    warn = sum(1 for lvl, _, _ in doc.results if lvl == doc.WARN)
    return {
        "ok": bad == 0,
        "bad": bad,
        "warn": warn,
        "results": [{"level": lvl, "name": n, "detail": d} for lvl, n, d in doc.results],
    }


@router.get("/sessions/scan")
async def scan_sessions(request: Request, limit: int = 20):
    """列出本机最近的 Codex 会话，给"把某个对话变成群成员"用。

    只读 ~/.codex/sessions，不碰会话内容本身。
    """
    guard(request)
    try:
        import codex_sessions
        rows = await asyncio.to_thread(codex_sessions.list_sessions, min(max(limit, 1), 100))
    except Exception as exc:
        raise HTTPException(400, f"扫描失败：{exc}")
    return {"ok": True, "count": len(rows), "sessions": rows}


# ---------------------------------------------------------------- Codex 接管
# Codex 只有两条真通道，别的都是死路：
#   queue  —— 消息进你桌面版那条会话（你在项目底下能同时看到），前提是
#             app-server 活着、那条会话的文件还在。
#   duplex —— 服务端自己起进程，回复干净，但界面上看不见（问「为什么手机发的
#             话桌面版没有」时，答案就是走了这条）。
# cdp 对 Codex 是死路：桌面版 allowDevtools=false，--remote-debugging-port 只在
# 启动瞬间打印一行就关。以前面板把这个选项摆出来，还让人「自己带调试端口打开」，
# 等于指了条走不通的路。现在 codex 卡片只有一个按钮，后台把这几件事一次做完。

def _codex_exe(cfg: dict) -> str:
    return str((cfg.get("codex_cmd") or ["codex"])[0])


def _daemon_probe(exe: str) -> tuple[bool, str]:
    try:
        out = subprocess.run([exe, "app-server", "daemon", "version"],
                             capture_output=True, text=True, timeout=25)
    except Exception as exc:
        return False, str(exc)
    blob = (out.stdout or "") + (out.stderr or "")
    ok = out.returncode == 0 and "Error:" not in blob and '"' in blob
    return ok, blob.strip()[:240]


def _daemon_up(cfg: dict) -> tuple[bool, str]:
    """app-server 在不在；不在就拉一次。桌面版开着时这一步是幂等的。"""
    exe = _codex_exe(cfg)
    ok, blob = _daemon_probe(exe)
    if ok:
        return True, "app-server 已在跑"
    try:
        subprocess.run([exe, "app-server", "daemon", "start"],
                       capture_output=True, text=True, timeout=90)
    except Exception as exc:
        return False, f"拉不起 app-server：{exc}"
    ok, blob = _daemon_probe(exe)
    return (True, "app-server 已拉起") if ok else (False, f"app-server 起不来：{blob or '无输出'}")


@router.get("/codex/targets")
async def codex_targets(request: Request, limit: int = 12):
    """最近的本机会话 + 当前绑的是哪条，给下拉直接渲染（省掉「先点扫描」）。"""
    guard(request)
    cfg = _read_cfg()
    spec = (cfg.get("sessions") or {}).get("codex") or {}
    cur = str(spec.get("id") or "").strip()
    try:
        import codex_sessions
        rows = await asyncio.to_thread(codex_sessions.list_sessions, min(max(limit, 1), 50))
    except Exception as exc:
        raise HTTPException(400, f"扫描失败：{exc}")
    for r in rows:
        r["current"] = str(r.get("id") or "") == cur
    # 回的是「真正会走哪条通道」，不是配置里写的字面值：codex 的 cdp 会被
    # sessions.mode_of 改判成投递，界面照着显示才不会自相矛盾。
    try:
        import sessions as _sessions
        mode = _sessions.mode_of("codex", cfg)
    except Exception:
        mode = str((cfg.get("session_mode") or {}).get("codex") or "")
    return {"ok": True, "current": cur, "bound_label": str(spec.get("label") or ""),
            "mode": mode, "targets": rows}


@router.post("/codex/takeover")
async def codex_takeover(request: Request):
    """一键接管：认会话 → 查文件 → 拉 daemon → 写成投递 → 回显能不能发。

    目标会话的挑法有三层，越靠前越优先：请求里指名的 → 已经绑过的 →
    本机最近用过的那条。全都没有就直说「先去桌面版开一个」，不去瞎猜。
    """
    guard(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    cfg = _read_cfg()
    steps: list[dict] = []

    want = str(body.get("thread") or "").strip()
    label = str(body.get("label") or "").strip()
    bound = (cfg.get("sessions") or {}).get("codex") or {}
    switched = bool(want) and want != str(bound.get("id") or "").strip()
    if not want:
        want = str(bound.get("id") or "").strip()
        label = label or str(bound.get("label") or "")
    if switched:
        # 换了目标就不能把上一条会话的名字继续挂着，否则 toast 会报出「已接管 A」
        # 而实际接的是 B——这种错位比没有名字更难查。
        label = ""
    if not want:
        try:
            import codex_sessions
            rows = await asyncio.to_thread(codex_sessions.list_sessions, 12)
        except Exception as exc:
            raise HTTPException(400, f"扫描本机会话失败：{exc}")
        if not rows:
            raise HTTPException(400, "本机一条 Codex 会话都没扫到——先在 Codex 桌面版里开一个再点接管")
        want = str(rows[0].get("id") or "")
        label = label or str(rows[0].get("title") or "")
        steps.append({"ok": True, "text": f"没绑过会话，自动选了最近一条：{label or want[:8]}"})

    try:
        from drivers import rollout
    except Exception as exc:
        raise HTTPException(400, f"读不到 drivers.rollout：{exc}")
    path = rollout.find(want)
    if not path:
        raise HTTPException(400, f"按 {want[:8]}… 找不到 rollout 文件——这个 id 过期了，或者不是这台机器上的会话")
    if not label:
        # 显示名优先用桌面版侧栏里的 name（「持气率预测 (3)」），没有才退回首句。
        # 面板和 toast 都读它，所以这里定下来，不要在两处各算一遍。
        try:
            import codex_sessions
            hit = await asyncio.to_thread(codex_sessions.lookup, want)
            label = str(hit.get("name") or hit.get("title") or "")
        except Exception:
            label = ""
    # 文件名有 60 多个字符，写进面板会折成三行；用户要知道的是「这条会话读得到」，
    # 不是它叫什么。真要看文件名去 rollout 目录。
    steps.append({"ok": True, "text": "会话文件找到了，这条会话能被读到"})

    # 接管选哪条通道，不该由用户去 config 里写。
    # 「能双向就双向」：双向才答得了审批和选择题，而这是接管之后唯一要的
    # 效果；投递只在这台 codex 没有 app-server 子命令时才用，并且当场说清
    # 代价（手机上答不了，得去电脑前点）—— 别让人以为接管完就什么都有了。
    import codex_app_server
    bidi, why = await asyncio.to_thread(codex_app_server.available, cfg)
    if bidi:
        cfg.setdefault("session_mode", {})["codex"] = "app-server"
        steps.append({"ok": True, "text": "通道：双向 —— 它要你选/要你点头会直接送到手机"})
    else:
        # 投递才需要 daemon 来接手，双向是我们自己起进程，不用它
        ok, msg = await asyncio.to_thread(_daemon_up, cfg)
        steps.append({"ok": ok, "text": msg})
        cfg.setdefault("session_mode", {})["codex"] = "queue"
        steps.append({"ok": False,
                      "text": f"通道：投递（{why}）—— 能派活，但需要审批时手机上答不了"})
    sess = dict(cfg.get("sessions") or {})
    spec = dict(sess.get("codex") or {})
    spec["id"] = want
    if label:
        spec["label"] = label
    sess["codex"] = spec
    cfg["sessions"] = sess
    backup = _save(cfg)                       # 顺带热重载，下一次派活就生效
    _ctx["db"].set_agent("codex", session_label=spec.get("label") or "")

    state = _codex_queue_state(_read_cfg())
    steps.append({"ok": True,
                  "text": f"接管完成，目标是 {spec.get('label') or want[:8]}；之后不用再点任何开关"})
    return {"ok": True, "backup": backup, "thread": want, "label": spec.get("label") or "",
            "mode": cfg.get("session_mode", {}).get("codex") or "",
            "steps": steps, "state": state}


@router.get("/antigravity/targets")
async def antigravity_targets(request: Request):
    """Antigravity 现在开着的会话 + 当前绑的是哪条。

    应用没开也照答：targets 空、online=false、detail 写清原因。比抛 500 强，
    面板至少能显示「桌面版没开」，而不是一个转不动的圈。"""
    guard(request)
    cfg = _read_cfg()
    spec = (cfg.get("sessions") or {}).get("antigravity") or {}
    cur = str(spec.get("id") or "").strip()
    try:
        import sessions as _sessions
    except Exception as exc:
        raise HTTPException(500, f"载入 sessions 失败：{exc}")
    rows: list[dict] = []
    detail = ""
    online = True
    try:
        rows = await asyncio.to_thread(_sessions.hub_conversations)
    except Exception as exc:
        online, detail = False, str(exc)
    for r in rows:
        r["current"] = str(r.get("id") or "") == cur
    return {"ok": True, "current": cur, "bound_label": str(spec.get("label") or ""),
            "mode": _sessions.mode_of("antigravity", cfg),
            "online": online, "detail": detail, "need_restart": False,
            "targets": rows}


@router.post("/antigravity/takeover")
async def antigravity_takeover(request: Request):
    """一键接管 Antigravity：不重启应用，直接用它已经开着的本地接口。

    和 codex 那条最大的区别就在这里。Antigravity 的调试端口只认启动命令行，
    要 CDP 就得把 ES 杀掉重开；可它的 language_server 本来就在本地开着
    agent 接口，杀掉重开纯属自伤——尤其是用启动器拉起来的那套环境，重开就没了。
    所以这条路径只做三件事：确认接口在 → 挑一条会话 → 写成 hub 通道。
    """
    guard(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    cfg = _read_cfg()
    steps: list[dict] = []
    try:
        import sessions as _sessions
    except Exception as exc:
        raise HTTPException(500, f"载入 sessions 失败：{exc}")

    try:
        rows = await asyncio.to_thread(_sessions.hub_conversations)
    except Exception as exc:
        raise HTTPException(400, f"连不上 Antigravity 的本地接口：{exc}。"
                                 "把桌面版打开（不用加任何启动参数）再点接管。")
    steps.append({"ok": True, "text": f"接口在，认出 {len(rows)} 条会话"})

    want = str(body.get("id") or body.get("thread") or "").strip()
    label = str(body.get("label") or "").strip()
    bound = (cfg.get("sessions") or {}).get("antigravity") or {}
    if not want:
        want = str(bound.get("id") or "").strip()
        label = label or str(bound.get("label") or "")
    if want and not any(str(r.get("id")) == want for r in rows):
        # 绑过的那条被删了。硬写回去只会让之后每次派活都报 conversation not found。
        steps.append({"ok": False, "text": f"原来绑的 {want[:8]}… 已经不在了，改选现在开着的"})
        want = ""
    if not want:
        if not rows:
            raise HTTPException(400, "Antigravity 里一条会话都没有——先在它里面开一个对话")
        rows = sorted(rows, key=lambda r: str(r.get("updated") or ""), reverse=True)
        want = str(rows[0].get("id") or "")
        label = label or str(rows[0].get("title") or "")
        steps.append({"ok": True, "text": f"选了最近在用的：{label or want[:8]}"})

    cfg.setdefault("session_mode", {})["antigravity"] = "hub"
    sess = dict(cfg.get("sessions") or {})
    spec = dict(sess.get("antigravity") or {})
    spec["id"] = want
    if label:
        spec["label"] = label
    sess["antigravity"] = spec
    cfg["sessions"] = sess
    backup = _save(cfg)
    _ctx["db"].set_agent("antigravity", session_label=spec.get("label") or "")
    steps.append({"ok": True,
                  "text": f"通道设成本地接口，目标是 {spec.get('label') or want[:8]}（没有重启它）"})
    return {"ok": True, "backup": backup, "thread": want,
            "label": spec.get("label") or "", "steps": steps,
            "mode": "hub", "need_restart": False}


# ---------------------------------------------------------------- 一键接管
# 点一下按钮，后端把一个成员换到 CDP 通道：
#   退出 → 带 --remote-debugging-port 重启 → 等端口 → 等对话面板 →
#   探 input/send/reply → 写 config.json → 热重载
# 重启的是被接管的那个应用，不是这个服务（服务是独立进程），所以能一口气做完。
# WorkBuddy 和 Antigravity 共用同一条链路，每个成员各自一份进度。
import cdp_bind as cb

_cdp_jobs: dict = {a: {"running": False, "state": "idle", "detail": "", "log": []}
                   for a in cb.AGENTS}


def _job(agent: str) -> dict:
    if agent not in cb.AGENTS:
        raise HTTPException(404, f"没有这个成员：{agent}")
    return _cdp_jobs[agent]


def _note_for(agent: str):
    def note(state: str, detail: str) -> None:
        job = _cdp_jobs[agent]
        job.update({"state": state, "detail": detail})
        log = list(job.get("log") or [])
        log.append({"ts": time.time(), "state": state, "detail": detail})
        job["log"] = log[-30:]
    return note


async def _cdp_task(agent: str, port: int, wait: float, restart: bool) -> None:
    job = _cdp_jobs[agent]
    note = _note_for(agent)
    try:
        cfg = _ctx["live_cfg"]() or {}
        res = await cb.takeover(agent, port=port, restart=restart, wait=wait,
                                cfg_path=_cfg_path(), server_port=int(cfg.get("port") or 8090),
                                note=note)
        # 「一键接管」只写了 drivers，没在 config.sessions 里留任何痕迹；而概览和
        # 手机端成员面板读的是 sessions[agent].label。结果就是：通道明明已经是
        # CDP、消息也能收发，界面上却一直挂着「未绑定会话」。
        await asyncio.to_thread(_stamp_session, agent, (res or {}).get("page") or "", port)
    except Exception as exc:
        note("error", str(exc))
    finally:
        job["running"] = False


def _stamp_session(agent: str, page_title: str, port: int) -> None:
    """接管成功后补一条「绑的是哪个窗口」，别让界面显示「未绑定会话」。

    只在用户没自己填过显示名时才补：人家起的名字（「论文配图」）比页面标题
    （常常只是个 "WorkBuddy"）有用得多，不能被机器覆盖。
    """
    try:
        cfg = _read_cfg()
        sess = dict(cfg.get("sessions") or {})
        cur = dict(sess.get(agent) or {})
        if (cur.get("label") or "").strip():
            return
        name = (cb.spec(agent) or {}).get("name") or agent
        title = (page_title or "").strip()
        # 标题太泛就等于没说：只保留有信息量的那种，否则写成「WorkBuddy · CDP 9223」
        cur["label"] = title if title and title.lower() != name.lower() else f"{name} · CDP {port}"
        sess[agent] = cur
        cfg["sessions"] = sess
        _save(cfg)
        # 只写状态表，不在这里 apply_config：本函数跑在线程池里，apply_config 会
        # 重建会话对象，放到工作线程上做没必要也不安全。概览和手机端读的都是
        # 这张状态表，写进去就够显示正确了；下次配置重载会再同步一次。
        _ctx["db"].set_agent(agent, session_label=str(cur["label"]))
    except Exception as exc:      # 补个显示名而已，失败不能影响接管结果
        _note_for(agent)("warn", f"绑定信息没写上：{exc}")


@router.get("/cdp/{agent}")
async def cdp_status(agent: str, request: Request):
    guard(request)
    job = _job(agent)
    cfg = _ctx["live_cfg"]() or {}
    # 和真正派活用同一个判断：缺省时 Codex 是 duplex，不是协作式。
    import sessions as _sessions
    mode = _sessions.mode_of(agent, cfg)
    drv = (cfg.get("drivers") or {}).get(agent) or {}
    port = int(drv.get("port") or cb.spec(agent)["port"]) if drv.get("port") else cb.spec(agent)["port"]
    url = str(drv.get("cdp_url") or "")
    if ":" in url.rsplit("/", 1)[-1]:
        try:
            port = int(url.rstrip("/").rsplit(":", 1)[-1])
        except ValueError:
            pass
    out = {"ok": True, "agent": agent, "mode": mode, "port": port,
           "port_open": cb.port_open(port),
           "app": cb.resolve_app(agent, cfg), **_html_safe_job(job), }
    # 内存里的 done 可能是上一次跑完留下的，而配置早被改回去了（手动切回协作式、
    # 或者测试结束还原）。这种陈旧的「成功」会让人以为已经接管好了，当 idle 处理。
    if not out.get("running") and out.get("state") == "done" and mode != "cdp":
        out.update({"state": "idle", "detail": ""})
    # 反过来，done 留下的选择器也可能和现在的配置不一致（后来手改过、或者
    # 测试写完又还原了）。空闲时一律以磁盘上的配置为准，别让人对着假值排查。
    elif not out.get("running") and out.get("state") == "done":
        if drv.get("input"):
            out["detail"] = (f"当前 CDP 选择器：input={drv.get('input')}，"
                             f"send={drv.get('send')}，reply={drv.get('reply')}")
    return out


def _html_safe_job(job: dict) -> dict:
    return {k: job.get(k) for k in ("running", "state", "detail", "log")}


@router.post("/cdp/{agent}")
async def cdp_start(agent: str, request: Request):
    """restart=true 走全流程；false 只重新探测（端口已经开着的时候）。"""
    guard(request)
    job = _job(agent)
    body = await request.json() if await request.body() else {}
    restart = bool(body.get("restart", True))
    port = int(body.get("port") or cb.spec(agent)["port"])
    wait = float(body.get("wait") or 180)

    if job.get("running"):
        return {"ok": True, "already": True, **_html_safe_job(job)}

    spec = cb.spec(agent)
    cfg = _ctx["live_cfg"]() or {}
    app = cb.resolve_app(agent, cfg)

    if restart:
        if platform.system() != "Darwin":
            raise HTTPException(
                400, f"一键重启目前只做了 macOS。请手动带 --remote-debugging-port 启动 {spec['name']}，再点「只重新探测」。")
        if not os.path.exists(app):
            raise HTTPException(400, f"没找到 {app}；在 config.json 里把 {spec['app_key']} 指到应用路径")
    elif not cb.port_open(port):
        raise HTTPException(400, f"端口 {port} 没开——{spec['name']} 不是带调试端口启动的，先点「一键接管」。")

    job.update({"running": True, "state": "starting", "detail": "开始…", "log": []})
    asyncio.create_task(_cdp_task(agent, port, wait, restart))
    return {"ok": True, "started": True, **_html_safe_job(job)}


# 老路径留个转发，免得旧书签/脚本 404
@router.get("/workbuddy/cdp")
async def wb_cdp_status_alias(request: Request):
    return await cdp_status("workbuddy", request)


@router.post("/workbuddy/cdp")
async def wb_cdp_start_alias(request: Request):
    return await cdp_start("workbuddy", request)


@router.post("/probe")
async def probe(request: Request):
    """探一个调试端口，把页面列表还给面板，顺便看看能不能认出是哪个应用。"""
    guard(request)
    body = await request.json()
    url = (body.get("url") or "").strip().rstrip("/")
    if not url.startswith("http"):
        raise HTTPException(400, "填 http://127.0.0.1:9222 这样的地址")
    try:
        from drivers.cdp import list_targets
        targets = await asyncio.to_thread(list_targets, url)
    except Exception as exc:
        raise HTTPException(400, f"连不上：{exc}")
    pages = [{"title": t.get("title"), "url": t.get("url"), "type": t.get("type")}
             for t in targets if t.get("type") == "page"]
    return {"ok": bool(pages), "count": len(pages), "pages": pages}


@router.post("/discover")
async def discover(request: Request):
    """扫 9222–9226，认出应用并（可选）写进 config.json。"""
    guard(request)
    body = await request.json() if await request.body() else {}
    write = bool(body.get("write"))

    from drivers import autodiscover

    found = []
    for port in autodiscover.DEFAULT_PORTS:
        d = await autodiscover.inspect(port)
        if d:
            found.append(d)

    out = [{
        "port": d["cdp_url"],
        "agent": d.get("_agent"),
        "title": d.get("_title"),
        "input": d.get("input"),
        "send": d.get("send"),
        "reply": d.get("reply"),
    } for d in found]

    if not write or not found:
        return {"ok": True, "found": out, "written": []}

    cfg = _read_cfg()
    drivers = dict(cfg.get("drivers") or {})
    modes = dict(cfg.get("session_mode") or {})
    written = []
    for d in found:
        aid = d.get("_agent")
        if not aid:
            continue
        # 只补空位，且绝不把整页容器/空选择器写进去——猜出来的值覆盖掉
        # 手调的那份，整页差分就会把上一轮答复当本轮答案（2.6.14 的事故）。
        draft, _dropped = sanitize_draft({k: v for k, v in d.items() if not k.startswith("_")})
        drivers[aid], _kept = merge_driver(drivers.get(aid) or {}, draft)
        modes[aid] = "cdp"
        written.append(aid)
    if written:
        cfg["drivers"] = drivers
        cfg["session_mode"] = modes
        _save(cfg)
    return {"ok": True, "found": out, "written": written}


# ---------------------------------------------------------------- 任务
@router.get("/tasks")
async def tasks(request: Request, status: str = "", limit: int = 100):
    guard(request)
    dbm = _ctx["db"]
    rows = dbm.recent_tasks(min(max(limit, 1), 500), status or None)
    # 把 blocked 任务对应的 approval 消息 id 带上，面板才能走 /api/approve
    # （审批要写回消息为「已批准/已拒绝」，老 task action 做不到这件事）。
    with dbm.conn() as c:
        approvals = {
            r["task_id"]: r["id"] for r in c.execute(
                "SELECT id, task_id FROM messages WHERE kind='approval' AND fmt='approval'"
            ).fetchall()
        }
    for t in rows:
        t["approval_id"] = approvals.get(t["id"], "")
    return {"ok": True, "count": len(rows), "tasks": rows, "counts": dbm.task_counts()}


@router.post("/tasks/{tid}/action")
async def task_action(tid: str, request: Request):
    guard(request)
    body = await request.json()
    action = body.get("action")
    dbm = _ctx["db"]
    task = dbm.get_task(tid)
    if not task:
        raise HTTPException(404, "没有这个任务")

    if action == "cancel":
        dbm.set_task(tid, "canceled")
        dbm.add_event(task.get("assignee"), tid, "canceled", {})
        note = dbm.add_message("me", "system", f"任务已取消：{(task.get('prompt') or '')[:60]}", tid)
        await _ctx["broadcast"]({"type": "message", "data": note})
        return {"ok": True, "status": "canceled"}

    if action in ("retry", "approve"):
        target = body.get("to") or task.get("assignee") or "codex"
        dbm.set_task(tid, "queued", assignee=target)
        dbm.add_event(target, tid, "retried" if action == "retry" else "approved", {})
        fresh = dbm.get_task(tid)
        await _ctx["dispatch"](fresh, target)
        return {"ok": True, "status": "queued", "assignee": target}

    if action == "reassign":
        target = body.get("to")
        if target not in ("codex", "workbuddy", "antigravity"):
            raise HTTPException(400, "to 只能是 codex / workbuddy / antigravity")
        dbm.set_task(tid, "queued", assignee=target)
        dbm.add_event(target, tid, "reassigned", {"from": task.get("assignee"), "to": target})
        note = dbm.add_message("me", "system", f"手动改派给 {target}。", tid)
        await _ctx["broadcast"]({"type": "message", "data": note})
        await _ctx["dispatch"](dbm.get_task(tid), target)
        return {"ok": True, "status": "queued", "assignee": target}

    raise HTTPException(400, "action 只能是 retry / approve / reassign / cancel")


# ---------------------------------------------------------------- 日志 / 备份
@router.get("/events")
async def events(request: Request, limit: int = 200):
    guard(request)
    return {"ok": True, "events": _ctx["db"].recent_events(min(max(limit, 1), 1000))}


@router.get("/logs")
async def logs(request: Request, limit: int = 200):
    guard(request)
    buf = _ctx["logs"]()
    return {"ok": True, "logs": buf[-min(max(limit, 1), 1000):]}


@router.post("/backup")
async def backup(request: Request):
    guard(request)
    src = _db_path()
    if not os.path.exists(src):
        raise HTTPException(400, "还没有数据库文件")
    base = _backup_dir()
    os.makedirs(base, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(base, f"chatroom-{stamp}.db")
    # WAL 模式下直接拷主文件可能丢最后几条，先 checkpoint 再拷
    with _ctx["db"].conn() as c:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    shutil.copy2(src, dest)
    return {"ok": True, "path": dest, "size": _size(dest), "human": _human(_size(dest))}


# ---------------------------------------------------------------- 访问控制
@router.get("/tailnet")
async def tailnet(request: Request):
    """面板顶部的「服务端 Tailscale 邮箱」：手机端要填它来校验服务端身份。

    配对码下线后这里只留身份信息，不再发码、不再管设备表。
    """
    guard(request)
    getter = _ctx.get("tailnet_self")
    dns_getter = _ctx.get("tailnet_dns")
    err_getter = _ctx.get("tailnet_error")
    try:
        dns = dns_getter() if callable(dns_getter) else ""
    except Exception:
        dns = ""
    return {
        "email": getter() if callable(getter) else "",
        # 本机 MagicDNS 名，面板拿它拼手机地址（http://<dns>:8090/?token=…）。
        # 空串表示没开 MagicDNS / 没登录，前端就保留原来的占位提示。
        "dns": dns or "",
        # 找不到 tailscale 命令时（打包后 PATH 里没有 /usr/local/bin）比
        # 「未登录」更常见，把真实原因带上，省得每次靠猜。
        "error": err_getter() if callable(err_getter) else "",
    }
