"""聊天室服务端。

职责：
  1. 给手机客户端提供页面和 WebSocket（client/ 目录）
  2. 接收指令 → 落库 → 分发给三个 agent
  3. Codex 走双工（服务端拉起进程、写 prompt、读 stdout）
     WorkBuddy / Antigravity 走协作（它们通过 MCP 工具自己来取）
  4. 所有消息 / 任务 / 事件进 SQLite
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import secrets
import shutil
import socket
import time
from collections import deque

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response

import artifacts
import checkpoints
import db
import media as media_lib
import panel_api
import permissions
import providers
import sessions
import tailscale_auth
from drivers import profiles as driver_profiles

BASE = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.join(BASE, "client")
CFG_PATH = os.environ.get("CHATROOM_CONFIG") or os.path.join(BASE, "config.json")

DEFAULT_CFG = {
    "token": "",
    "port": 8090,
    "workdir": os.path.expanduser("~"),
    "codex_cmd": ["codex", "exec", "{prompt}"],
    "codex_resume": True,
    "codex_json": True,
    "codex_skip_git_check": True,
    "timeout": 900,
    # 派活时要不要给成员塞一段「房间上下文」（其他成员状态 / 最近动作）。
    # off：原话直发，成员只看得到你打的字；brief：只塞一行成员状态；
    # full：连最近动作一起塞（多成员并行时最稳，但会污染成员的会话历史）。
    # 由服务端决定并执行——客户端只管把你说的话原样转过来。
    "room_context": "off",
    "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cdp"},
    "drivers": {},
    "require_approval": True,
    # 鉴权模式：token（默认）/ tailscale（只认 tailnet 身份）/ both（任一种）
    "auth": {
        "mode": "token",
        "tailscale_cmd": "tailscale",
        "allowed_users": [],
        "cache_seconds": 10,
    },
    "scheduler": {
        "enabled": True,
        "tick": 10,
        "nudge_after": 180,
        "reassign_after": 900,
        "offline_after": 300,
        # 领走后多久没回音算失败。改派只救 queued，running 卡住只能靠这道兜底。
        "stale_after": 1800,
        # 会话租约：同一身份同一时刻只允许一个活跃会话（见 db.acquire_lease）。
        # 手上握着 running 任务的会话不看这个时间——它就是在干活；这条只管
        # 「空闲会话多久之后可以让位」，短一点换会话才不用干等。
        "lease_ttl": 240,
        "fallback": "codex",
    },
}

CFG = dict(DEFAULT_CFG)
if os.path.exists(CFG_PATH):
    with open(CFG_PATH, encoding="utf-8") as f:
        CFG.update(json.load(f))


def heal_drivers(cfg: dict) -> list[str]:
    """把被「自动发现」猜坏的选择器换回已知配置。

    猜出来的 reply 如果是整页容器（`div.conversation-page-chrome` 这种），
    差分看到的是页面重排，不是新答复——症状就是问 A 答 B、答复停在上
    一轮。这种值一律不认，宁可换成默认正文选择器。手调过的其它值不动。
    """
    drivers = cfg.get("drivers")
    if not isinstance(drivers, dict):
        return []
    notes: list[str] = []
    for aid, spec in list(drivers.items()):
        if not isinstance(spec, dict):
            continue
        fixed, changed = driver_profiles.heal(aid, spec)
        if changed:
            drivers[aid] = fixed
            notes.append(f"{aid}（{'/'.join(changed)}）")
    return notes


_HEALED = heal_drivers(CFG)


def persist_drivers(cfg: dict) -> bool:
    """把自愈结果写回配置文件：只换 drivers 段，其它键原样保留。

    只修内存不管文件，等于让配置文件继续骗人——面板上显示整页容器，手上
    再跑一次自动发现又照着它覆盖一遍。写之前先备份，写完原子替换。
    """
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            disk = json.load(f)
        disk["drivers"] = cfg.get("drivers") or {}
        bak = CFG_PATH + ".bak-" + time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(CFG_PATH, bak)
        tmp = CFG_PATH + ".heal.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(disk, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CFG_PATH)
        return True
    except Exception as exc:  # 修不好也得能起来，只是下次还得再修一遍
        logging.getLogger("chatroom").warning("自愈结果没能写回配置：%s", exc)
        return False


if _HEALED:
    logging.getLogger("chatroom").warning(
        "驱动配置自愈：%s —— 原值像整页容器，整页差分会把上一轮的答复当成本轮的。",
        "、".join(_HEALED))
    if persist_drivers(CFG):
        logging.getLogger("chatroom").warning("自愈结果已写回 %s（原文件有备份）", CFG_PATH)

TOKEN = CFG.get("token") or ""
LOOPBACK = {"127.0.0.1", "::1", "localhost"}

# tailnet 身份鉴权。默认关着，老配置升上来不用改任何东西。
def _auth_cfg() -> dict:
    return {**DEFAULT_CFG["auth"], **(CFG.get("auth") or {})}


AUTH_MODE = str(_auth_cfg().get("mode") or "token").lower()
if AUTH_MODE not in ("token", "tailscale", "both"):
    AUTH_MODE = "token"
TS_AUTH = tailscale_auth.TailscaleAuth(
    cmd=str(_auth_cfg().get("tailscale_cmd") or "tailscale"),
    allowed_users=_auth_cfg().get("allowed_users") or (),
    cache_seconds=float(_auth_cfg().get("cache_seconds") or 10),
)


def _trusted_tailnet(host: str) -> bool:
    if AUTH_MODE not in ("tailscale", "both"):
        return False
    return TS_AUTH.is_trusted(host)

# 危险指令提示。这只是「提醒确认」，不是沙箱——agent 自己生成的命令不走这里。
# 原正则只认 rm -rf 这一种写法，rm -fr / rm -r -f 都能绕过去。
_DANGER_PATTERNS = [
    # rm -rf / rm -fr / rm -r -f / rm -f -r / rm -- -rf
    r"\brm\b\s+(?:--\s+)?(?:-{1,2}[a-zA-Z]+\s+)*-{1,2}[a-zA-Z]*[rf][a-zA-Z]*\b",
    r"\brd\s+/s\b",
    r"\bdel\s+/[sq]\b",
    r"\bformat\s+[a-z]:",
    r"\bgit\s+push\b[^\n]*?\s(?:--force|-f)\b",
    r"\bgit\s+reset\s+--hard\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\breg\s+delete\b",
    r"\bRemove-Item\b[^\n]*?-Recurse",
    r"\bmkfs(\.\w+)?\b",
    r"\bdd\s+if=",
    r"\bchmod\s+-R\s+777\b",
]
DANGER = re.compile("|".join(_DANGER_PATTERNS), re.IGNORECASE)

app = FastAPI(title="Agent Room")
HUB: set[WebSocket] = set()
# 每条 socket 对应的对端地址，用来在同设备重连时清掉旧连接
HUB_PEER: dict[WebSocket, str] = {}

# 「等你选择」的待答卡片：消息 id → Future，值是用选择的序号。
#
# 用消息 id 当键而不是任务 id：同一条任务里可能连续问两次（先问方向、再问
# 细节），按任务 id 会把两次的答案串起来。人可能几分钟才看到，所以这里不限时，
# 驱动那边也会把等待时间从 timeout 里扣掉。
PENDING_ANSWERS: dict[int, asyncio.Future] = {}
# 权限审批：和 ask 一样用消息 id 当键，值是 True/False（批准/拒绝）。
# 分开存是因为回答方式不同：ask 要点第几个选项，approval 只有允许/拒绝。
PENDING_APPROVALS: dict[int, asyncio.Future] = {}
db.init()
# Driver/Adapter 双注册表：SESSIONS 仍按 agent id 索引，但实例由注册表解析，
# 上层代码（派活/调度）一行不用改；配置里换驱动时 adapter 会自动重建。
ADAPTERS = providers.AdapterRegistry()
INSTANCES = providers.InstanceRegistry(CFG)
SESSIONS = {aid: ADAPTERS.get(aid, CFG) for aid in ("codex", "workbuddy", "antigravity")}
# 双工/CDP 的会话共用输入框和一条 WebSocket：两条任务同时 ask() 会互相打断、
# 结果串线。每个 agent 一个「正在跑」标记，串行执行；协作式不走这里。
# 用同步 bool 而不是 asyncio.Lock：检查和占位之间不能有 await，否则两条
# 并发请求会在任务真正持锁前都通过检查，锁就白设了。
BUSY: set[str] = set()
WARNED: dict[str, float] = {}
STARTED = time.time()
LOG = logging.getLogger("room")


class _RingHandler(logging.Handler):
    """把最近的日志留在内存里，面板上直接看，不用回去翻控制台窗口。"""

    def __init__(self, cap: int = 400):
        super().__init__()
        self.buf: deque = deque(maxlen=cap)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.buf.append({
                "ts": record.created,
                "level": record.levelname,
                "source": record.name,
                "text": record.getMessage()[:2000],
            })
        except Exception:
            pass


RING = _RingHandler()
logging.getLogger().addHandler(RING)
logging.getLogger("uvicorn.error").addHandler(RING)


def log_note(text: str, level: str = "INFO") -> None:
    """写一条到面板的「运行日志」。

    不走 logging 过滤：控制台用 --log-level warning 跑的时候，INFO 会被丢掉，
    但面板上正需要这些「谁在什么时候起了什么任务」的记录。
    """
    RING.buf.append({"ts": time.time(), "level": level, "source": "room", "text": text})

# 把「绑定的是哪个会话」写进状态表，前端据此显示。
# 空 label 也要写：解绑之后如果只跳过空值，界面上会一直挂着上一个任务的
# 名字，看着像还绑着。
for _aid, _spec in (CFG.get("sessions") or {}).items():
    _spec = _spec or {}
    _label = _spec.get("label") or _spec.get("expect_title") or ""
    db.set_agent(_aid, session_label=str(_label))


def apply_config(new_cfg: dict) -> None:
    """把改过的配置灌进运行中的进程：除端口外都热生效，不用重启。

    面板保存配置后走这里。端口改不了是因为监听套接字已经绑好了，
    那种改动只能重启服务端。
    """
    global TOKEN
    # 用默认值兜底：手写/精简过的 config.json 只给几个键时，
    # 直接 clear+update 会把 timeout、scheduler 这些默认值抹掉，
    # 之后就报 KeyError。
    merged = dict(DEFAULT_CFG)
    merged.update(new_cfg or {})
    heal_drivers(merged)
    CFG.clear()
    CFG.update(merged)
    TOKEN = CFG.get("token") or ""

    global AUTH_MODE
    acfg = _auth_cfg()
    AUTH_MODE = str(acfg.get("mode") or "token").lower()
    if AUTH_MODE not in ("token", "tailscale", "both"):
        AUTH_MODE = "token"
    TS_AUTH.configure(
        str(acfg.get("tailscale_cmd") or "tailscale"),
        acfg.get("allowed_users") or (),
        float(acfg.get("cache_seconds") or 10),
    )

    # 配置重载：注册表负责按新 driver 重建 adapter，并清掉旧实例（否则面板
    # 显示新通道、实际还在用旧的那个对象，排查起来最费劲）。
    SESSIONS.clear()
    ADAPTERS.snapshot()  # 触发一次，下面用 drop 清掉每个旧 adapter
    for aid in ("codex", "workbuddy", "antigravity"):
        ADAPTERS.drop(aid)
    SESSIONS.update({aid: ADAPTERS.get(aid, CFG) for aid in ("codex", "workbuddy", "antigravity")})

    SCHED.clear()
    SCHED.update({**DEFAULT_CFG["scheduler"], **(CFG.get("scheduler") or {})})

    for aid, spec in (CFG.get("sessions") or {}).items():
        spec = spec or {}
        label = spec.get("label") or spec.get("expect_title") or ""
        db.set_agent(aid, session_label=str(label))

    LOG.info("配置已重载：%s", ", ".join(sorted(new_cfg.keys())))
    log_note(f"配置已重载：{', '.join(sorted(new_cfg.keys()))}")


log_note(f"服务启动：端口 {CFG.get('port')}，工作目录 {CFG.get('workdir')}，"
     f"成员 {', '.join(SESSIONS)}，鉴权 {AUTH_MODE}，token {'已设置' if TOKEN else '为空'}")

if AUTH_MODE in ("tailscale", "both") and not (_auth_cfg().get("allowed_users") or []):
    log_note("警告：auth.mode=tailscale/both 但 allowed_users 为空 —— "
             "tailnet 里任何成员都能控制这台机器。强烈建议填自己的邮箱。")


async def broadcast(payload: dict) -> None:
    dead = []
    text = json.dumps(payload, ensure_ascii=False, default=str)
    for ws in list(HUB):
        try:
            await ws.send_text(text)
        except Exception:
            dead.append(ws)
    for ws in dead:
        HUB.discard(ws)


async def announce_task_end(tid: str, agent_id: str, status: str, text: str,
                            seconds: float | None = None) -> None:
    """单独一帧「任务结束了」，只给客户端做提醒用。

    不复用 final 帧：final 是「替换气泡内容」，客户端拿它渲染 markdown；
    通知要的是「谁、成没成、跑了多久、一句话摘要」，而且协作式任务根本没有
    流式气泡。两件事放在一帧里，前端迟早要猜这个 final 到底是不是终点。
    """
    task = db.get_task(tid) or {}
    if seconds is None:
        seconds = max(0.0, time.time() - float(task.get("ts") or time.time()))
    await broadcast({
        "type": "task_end", "task": tid, "agent": agent_id, "status": status,
        # 摘要只留一行：通知栏放不下整段，也没必要
        "text": (text or "").strip()[:400],
        "seconds": int(seconds),
    })


def _client_host(request) -> str:
    """HTTP 和 WebSocket 共用一个取源地址的入口。

    不要各自去读 `request.client` / `ws.client`：两处一旦分叉，就会出现
    「HTTP 通了但 WS 收不到推送」这种最难查的半通状态，而且自测也没法
    用一个桩函数同时覆盖两条路径。
    """
    return (request.client.host if request.client else "") or ""


def auth(request: Request) -> None:
    """校验 HTTP 请求来源。三种模式：

      token      —— 只看 x-token（默认，老行为）
      tailscale  —— 本机或 tailnet 成员，token 忽略
      both       —— token 或 tailnet 成员，任一种通过

    注意：配了 token 之后，连本机请求也必须带 token —— 面板自己会把
    URL 里的 token 写到请求头里，这不是多余要求。
    """
    supplied = request.query_params.get("token") or request.headers.get("x-token") or ""
    host = _client_host(request)
    local = host in LOOPBACK
    email = None if local or AUTH_MODE == "token" else TS_AUTH.identify(host)

    # 配对码已下线（2026-12-03）：同一 tailnet 的设备凭身份就能进，码从来没被
    # 核销过，留着只是让手机端多填一项、让面板多一块看不懂的区域。要收紧就
    # 收在 tailnet 账号和 token 上——那两道才是真正在拦人的。
    if AUTH_MODE == "tailscale":
        if local or email:
            return
        raise HTTPException(status_code=403, detail="tailnet 身份未通过")

    if TOKEN:
        if secrets.compare_digest(str(supplied), str(TOKEN)):
            return
        if AUTH_MODE == "both" and email:
            return
        raise HTTPException(status_code=401, detail="bad token")

    if local:
        return
    if AUTH_MODE == "both" and _trusted_tailnet(host):
        return
    raise HTTPException(status_code=403, detail="未授权：需要 token 或 tailnet 身份")


# ---------------------------------------------------------------- 客户端
#
# 网页聊天页（/）已删：这个服务是给「人不在家、只拿手机」的场景用的，
# 手机上有 App，再多养一份网页聊天界面就要跟着改两套 markdown 渲染和
# 折叠逻辑。
#
# 但桌面控制台 /panel 留着——它是在这台电脑上排查状态用的，和手机端不是
# 一回事。数据接口在 /api/panel，只认本机来源。
#
# 现在 / 只回一句话，免得有人拿浏览器打开看到 404 以为服务挂了。
@app.get("/")
async def index():
    return {
        "ok": True,
        "service": "Agent Room",
        "version": panel_api.VERSION,
        "hint": "消息请用 Agent Room App；电脑上排查状态打开 /panel。",
    }


@app.get("/panel", response_class=HTMLResponse)
async def panel():
    """桌面控制台页面。数据接口在 /api/panel，只认本机来源。"""
    with open(os.path.join(CLIENT, "panel.html"), encoding="utf-8") as f:
        return f.read()


@app.get("/icon.svg")
async def icon():
    return FileResponse(os.path.join(CLIENT, "icon.svg"), media_type="image/svg+xml")


@app.get("/api/state")
async def state(request: Request):
    auth(request)
    return {
        "messages": db.recent_messages(60),
        "agents": db.agents(),
        "events": db.recent_events(20),
        "stats": db.stats(),
        "sessions": {k: getattr(v, "mode", v.kind) for k, v in SESSIONS.items()},
    }


@app.get("/api/messages")
async def messages(request: Request, before: int = 0, limit: int = 60):
    """翻更早的历史。

    before 是「当前最早那条」的 id，不是页码：翻的时候房间里还在收新消息，
    页码会被插进来的新行顶得重复或漏项，id 游标不会。
    """
    auth(request)
    size = max(1, min(limit, 100))
    if before > 0:
        rows, has_more = db.messages_before(before, size)
    else:
        rows = db.recent_messages(size)
        has_more = len(rows) == size
    return {
        "messages": rows,
        "has_more": has_more,
        "oldest": rows[0]["id"] if rows else 0,
    }


def _size_label(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1048576:.1f} MB"


@app.post("/api/artifacts")
async def artifact_upload(request: Request):
    """agent 把一个文件交到房间。正文走 base64，不进 WS 帧。"""
    auth(request)
    body = await request.json()
    try:
        data = base64.b64decode(body.get("content") or "", validate=True)
    except Exception:
        raise HTTPException(400, "content 不是合法的 base64")
    if not data:
        raise HTTPException(400, "空文件")
    try:
        art = artifacts.save(
            data, body.get("name") or "artifact",
            kind=body.get("kind") or "upload",
            task_id=body.get("task_id") or None,
            agent_id=body.get("agent") or "me",
            mime=body.get("mime") or None,
        )
    except ValueError as exc:
        raise HTTPException(413, str(exc))

    msg = db.add_message(body.get("agent") or "me", "artifact",
                         f"{art['name']} · {_size_label(art['size'])}",
                         art["task_id"], meta={"artifact": art})
    await broadcast({"type": "message", "data": msg})
    return {"ok": True, "artifact": art, "message_id": msg["id"]}


@app.get("/api/artifacts")
async def artifact_list(request: Request, limit: int = 50, task_id: str = ""):
    auth(request)
    return {"artifacts": db.list_artifacts(max(1, min(limit, 100)), task_id or None)}


@app.get("/api/artifacts/{aid}")
async def artifact_get(request: Request, aid: str, inline: int = 0):
    """下载。鉴权跟其他接口一模一样；裸静态目录等于把房间公开。"""
    auth(request)
    meta = db.get_artifact(aid)
    if not meta:
        raise HTTPException(404, "产物不存在")
    path = artifacts.file_path(aid)
    if not path:
        raise HTTPException(404, "产物文件已经丢失")
    # HTML / SVG 绝不内联，只允许纯文本一类预览，其余一律下载
    as_inline = bool(inline) and meta["mime"] in artifacts.INLINE_TYPES
    return FileResponse(
        path, media_type=meta["mime"], filename=meta["name"],
        content_disposition_type="inline" if as_inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/artifacts/{aid}/thumb")
async def artifact_thumb(request: Request, aid: str, side: int = 480):
    """图片缩略图。按 id 缓存，没装 Pillow 时退回原图内联。"""
    auth(request)
    if not db.get_artifact(aid):
        raise HTTPException(404, "产物不存在")
    t = artifacts.thumbnail(aid, max(64, min(side, 1024)))
    if t is None:
        return await artifact_get(request, aid, inline=1)
    return Response(
        content=t[0], media_type=t[1],
        headers={"Cache-Control": "public, max-age=86400",
                 "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/media")
async def media(request: Request, src: str = ""):
    """正文里的图片。

    agent 贴的图多半是「这台电脑上的一个路径」（截图、matplotlib 出图），手机
    上没有那个文件系统，照原样去请求只会得到一片空白。这里替手机把图读出来：
    本地路径直接读，网络图代取，都只回图片本身。

    不走 /api/artifacts：那条路要求先入库（有 id、有元数据、占 50MB 配额），
    而正文里的引用是 agent 随手写的、下次可能就不在了，没必要为它建一条产物
    记录。缓存交给 Cache-Control。
    """
    auth(request)
    try:
        data, mime = await asyncio.to_thread(media_lib.load, src, CFG.get("workdir", ""))
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    return Response(
        content=data, media_type=mime,
        headers={"Cache-Control": "private, max-age=600",
                 "X-Content-Type-Options": "nosniff"},
    )


@app.delete("/api/artifacts/{aid}")
async def artifact_delete(request: Request, aid: str):
    auth(request)
    meta = db.get_artifact(aid)
    if not meta:
        raise HTTPException(404, "产物不存在")
    db.remove_artifact(aid)
    try:
        os.remove(os.path.join(artifacts.DIR, meta["path"]))
    except OSError:
        pass
    import glob
    for t in glob.glob(os.path.join(artifacts.THUMB_DIR, aid + "-*.jpg")):
        try:
            os.remove(t)
        except OSError:
            pass
    return {"ok": True}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, token: str = ""):
    # WebSocket 的鉴权规则必须跟 HTTP 一模一样，不然 App 会出现
    # 「HTTP 通了但收不到推送」这种最难查的半通状态。
    host = _client_host(ws)
    local = host in LOOPBACK
    email = None if local or AUTH_MODE == "token" else TS_AUTH.identify(host)

    # 和 HTTP 侧同一套规则：本机、token、tailnet 身份，三选一即可。
    if AUTH_MODE == "tailscale":
        ok = local or bool(email)
    elif TOKEN:
        ok = secrets.compare_digest(str(token), str(TOKEN)) or bool(email)
    else:
        ok = local or bool(email)

    if not ok:
        await ws.close(code=4401 if TOKEN and AUTH_MODE != "tailscale" else 4403)
        return
    await ws.accept()
    # 同一个 tailnet 设备重连时，把它上一轮留下的 socket 关掉。
    # 隧道闪断时那些老连接会变成僵尸：服务端还在往里写（每条卡 500 多字节），
    # 手机那头早就不读了。留着的坏处是广播要写两遍、握手日志也乱。
    # 只对非本机地址做这件事：本机多个浏览器标签是正常用法，不能互相踢。
    if host not in LOOPBACK:
        for old in [w for w in list(HUB) if HUB_PEER.get(w) == host]:
            HUB.discard(old)
            HUB_PEER.pop(old, None)
            try:
                await old.close(code=4000, reason="新的连接接管了这条")
            except Exception:
                pass
    HUB.add(ws)
    HUB_PEER[ws] = host
    try:
        await ws.send_text(json.dumps({
            "type": "bootstrap",
            "messages": db.recent_messages(60),
            "agents": db.agents(),
        }, ensure_ascii=False, default=str))
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        HUB.discard(ws)
        HUB_PEER.pop(ws, None)


# ---------------------------------------------------------------- 执行
def _context_for(agent_id: str) -> str:
    """派活前缀。返回空串表示「不塞任何东西」——这是默认。

    三种档位由配置 room_context 决定，客户端不参与：
      off   —— 直发原话（默认）
      brief —— 一行「其他成员：谁在忙 / 谁离线」
      full  —— brief + 最近几条动作事件（task_started / task_done……）

    为什么要这个开关：full 对「多成员并行、要互相避让」有用，但它会把
    房间里的内部事件名（`me task_created` 这种）写进成员自己的会话历史；
    单干时全是噪音，用户看到的会是「我发一句话，前面多了一大段别人」。
    """
    mode = str(CFG.get("room_context") or "off").lower()
    if mode not in ("brief", "full"):
        return ""
    peers = [a for a in db.agents() if a["id"] != agent_id]
    others = " | ".join(f"{a['name']}: {a['status']} {a['activity']}".strip() for a in peers)
    head = f"[房间上下文] 其他成员：{others}。"
    if mode == "brief":
        return head + "\n"
    recent = [e for e in db.recent_events(6) if e["type"] != "message"]
    ctx = "；".join(f"{e['agent_id'] or 'me'} {e['type']}" for e in recent)
    return head + f"最近动作：{ctx or '无'}。\n"


def _prompt_for(task: dict, agent_id: str, sess) -> str:
    """交给成员的最终文本。房间上下文关掉时就是原话，一个字都不加。

    CDP 直控的是 IDE 自己的会话，它有自己的上下文，不需要我们再塞一份。
    """
    if isinstance(sess, sessions.CDPSession):
        return task["prompt"]
    ctx = _context_for(agent_id)
    return f"{ctx}[我的任务] {task['prompt']}" if ctx else task["prompt"]


async def run_duplex(task: dict, agent_id: str) -> None:
    tid = task["id"]
    sess = SESSIONS[agent_id]
    # 产物要能追溯到任务；session 自己不知道 task_id，只能由派活的人塞进去。
    sess.task_id = tid
    db.set_task(tid, "running", assignee=agent_id)
    db.set_agent(agent_id, "working", f"执行 {tid}")
    db.add_event(agent_id, tid, "task_started", {"prompt": task["prompt"]})
    # turn 开始前打快照。失败（不是 git 仓库）就留空，UI 不显示回滚按钮。
    before = checkpoints.snapshot(CFG.get("workdir", ""), tid, "before")
    db.set_checkpoint(tid, "before", before)
    await broadcast({"type": "agents", "data": db.agents()})

    stream_msg = db.add_message(agent_id, "agent", "", task_id=tid, meta={"stream": True})
    await broadcast({"type": "message", "data": stream_msg})

    # 交给成员的文本由服务端决定（room_context=off 时就是原话）
    prompt = _prompt_for(task, agent_id, sess)

    async def on_chunk(line: str) -> None:
        await broadcast({"type": "chunk", "id": stream_msg["id"], "text": line})

    async def on_prompt(question: str, options: list[str], spec: dict | None = None):
        """agent 卡在「等你选」上：把题面和选项发出去，然后等人回。

        fmt 用 ask 而不是 plain：客户端据此把它渲染成「问题 + 选项卡片」。
        spec 是驱动给的附加能力（multiSelect / allowCustomAnswer / dismissible /
        结构化选项），缺省值让老驱动和老客户端照常工作。

        答案支持三种形态，混在一条消息里回：
          {"choice": 2}                    单选（老客户端只回一个整数也认）
          {"choices": [0, 2], "custom": ""}  多选 + 自定义答案
          {"dismiss": true}                跳过不答
        回写时统一转成人类可读的一行正文，前端收到 final 就把卡片换成文本。
        """
        spec = spec or {}
        # 结构化选项：驱动可能给 [{label, description, preview}]，也可能只给字符串。
        raw_opts = spec.get("options") or options
        details = []
        for i, o in enumerate(raw_opts):
            if isinstance(o, dict):
                details.append({
                    "label": str(o.get("label") or o.get("text") or
                                 (options[i] if i < len(options) else "")),
                    "description": str(o.get("description") or ""),
                    "preview": str(o.get("preview") or ""),
                })
            else:
                details.append({"label": str(o), "description": "", "preview": ""})
        ask_meta = {
            "options": options,
            "details": details,
            "multiSelect": bool(spec.get("multiSelect", False)),
            "allowCustomAnswer": bool(spec.get("allowCustomAnswer", True)),
            "dismissible": bool(spec.get("dismissible", True)),
        }
        ask = db.add_message(agent_id, "ask", question or "（需要你选择）",
                             task_id=tid, meta=ask_meta, fmt="ask")
        # meta 要一起带上：add_message 的返回值里没有 meta，而两端的 render
        # 都靠它拿选项和能力开关。重连走 bootstrap 时是从库里读的，那份有。
        await broadcast({"type": "message", "data": {**ask, "meta": ask_meta}})
        # 成员状态保持 working，只把 activity 改掉：状态机里没有 waiting，
        # 多造一个状态会让两端的头像/圆点显示不一致。
        db.set_agent(agent_id, "working", "等你选择")
        await broadcast({"type": "agents", "data": db.agents()})

        fut = asyncio.get_running_loop().create_future()
        PENDING_ANSWERS[ask["id"]] = fut
        try:
            answer = await fut
        finally:
            PENDING_ANSWERS.pop(ask["id"], None)

        # 老客户端回整数，新客户端回 dict；统一成 dict
        if isinstance(answer, int):
            answer = {"choice": answer}
        if not isinstance(answer, dict):
            answer = {}
        choices = answer.get("choices")
        if choices is None and "choice" in answer:
            choices = [answer["choice"]]
        choices = [int(c) for c in (choices or []) if isinstance(c, int) and 0 <= c < len(options)]
        custom = str(answer.get("custom") or "").strip()
        dismissed = bool(answer.get("dismiss"))

        picked = [options[c] for c in choices]
        if dismissed:
            summary = "已跳过，没有作答"
        else:
            summary = "已选择：" + ("、".join(picked) if picked else "（未选项）")
            if custom:
                summary += f"\n补充：{custom}"
        text = f"{question}\n\n→ {summary}"
        db.set_message_content(ask["id"], text, "plain",
                               meta={**ask_meta, "chosen": choices, "custom": custom,
                                     "dismissed": dismissed})
        await broadcast({"type": "final", "id": ask["id"], "text": text,
                         "fmt": "plain", "steps": [], "task": tid,
                         "agent": agent_id, "status": "running"})
        # 选完了接着干活，别让成员列表一直停在「等你选择」上
        db.set_agent(agent_id, "working", f"执行 {tid}")
        await broadcast({"type": "agents", "data": db.agents()})
        # 驱动拿到的答案：单选给整数（兼容老驱动），多选/自定义给 dict
        if dismissed:
            return {"dismiss": True}
        if len(choices) == 1 and not custom:
            return choices[0]
        return {"choices": choices, "custom": custom}

    text, ok = await sess.run(prompt, on_chunk, on_prompt)
    text = text or "(无输出)"
    fmt = getattr(sess, "last_fmt", "plain") if ok else "plain"
    steps = list(getattr(sess, "last_steps", []) or []) if ok else []

    # 流式阶段推给手机的是一行行纯文本，结束这里替换成「原样」的正文。
    # fmt 和 steps 一起写：前端据此决定渲染方式，不用再靠猜。
    db.set_message_content(stream_msg["id"], text, fmt,
                           meta={"stream": False, "steps": steps} if steps
                           else {"stream": False})
    # 跑的过程中任务可能已经被改派（面板手动改、或者被判超时），这时候结果只
    # 作为一条普通消息留着，不该把别人正在做的任务改成「完成」。
    accepted, why = db.finish_task(tid, agent_id, "done" if ok else "failed",
                                   result=text if ok else None,
                                   error=None if ok else text)
    status = ("done" if ok else "failed") if accepted else "superseded"
    # turn 结束后打快照，和 before 配成一对；diff 就是这一轮 agent 真正改的东西。
    after = checkpoints.snapshot(CFG.get("workdir", ""), tid, "after")
    db.set_checkpoint(tid, "after", after)
    db.set_agent(agent_id, "idle", "")
    if accepted:
        db.add_event(agent_id, tid, "task_done" if ok else "task_failed", {"chars": len(text)})
    else:
        db.add_event(agent_id, tid, "done_ignored", {"reason": why})
        log_note(f"{agent_id} 的 {tid} 结果没被采纳（{why}），只留了消息", "WARNING")
    if not ok:
        log_note(f"{agent_id} 执行 {tid} 失败：{text[:160]}", "WARNING")
    await broadcast({"type": "final", "id": stream_msg["id"], "text": text,
                     "fmt": fmt, "steps": steps,
                     "task": tid, "agent": agent_id, "status": status})
    if accepted:
        await announce_task_end(tid, agent_id, status, text,
                                seconds=time.time() - float(task.get("ts") or time.time()))
    await broadcast({"type": "agents", "data": db.agents()})


# 派发是按 agent 串行入队的：dispatch 里第一件事就是 await sess.ensure()，
# 两条消息同时进来会各建一个 CDP 驱动去连同一个调试端口，轻则白连两次，
# 重则后一条把前一条的驱动顶掉。锁只罩住「确保会话 + 占 BUSY」这一小段，
# 真正的活还是 _run_serial 后台跑，HTTP 请求不等它。
_DISPATCH_LOCKS: dict[str, asyncio.Lock] = {}


async def dispatch_bg(task: dict, agent_id: str) -> None:
    lock = _DISPATCH_LOCKS.setdefault(agent_id, asyncio.Lock())
    async with lock:
        await dispatch(task, agent_id)


async def dispatch(task: dict, agent_id: str) -> None:
    sess = SESSIONS.get(agent_id)
    if isinstance(sess, sessions.CDPSession):
        try:
            await sess.ensure()
        except sessions.DriverUnavailable as exc:
            log_note(f"{agent_id} 调试端口连不上，任务 {task['id']} 退回队列：{exc}", "WARNING")
            # 同一个 agent 十分钟内只提示一次，避免每条消息都刷屏
            now = time.time()
            if now - WARNED.get(agent_id, 0) > 600:
                WARNED[agent_id] = now
                note = db.add_message(
                    "me", "system",
                    f"{agent_id} 的调试端口连不上（{exc}），任务先留在队列里，"
                    f"等它自己 room_pull 来取。",
                    task["id"],
                )
                await broadcast({"type": "message", "data": note})
            await broadcast({"type": "task", "data": task})
            return
    if sess and sess.kind == "duplex":
        if agent_id in BUSY:
            # 忙的时候不能硬塞第二条：模拟点击会打断第一条的回复，
            # 两条 ask() 还会共用一条 WebSocket 把结果串了。
            # 任务仍是 queued，跑完上一条再回来接着派。
            note = db.add_message(
                "me", "system",
                f"{agent_id} 正在忙，任务已排队，等它这条干完会自动开始。"
                f"（长按这条可以撤回）",
                task["id"],
            )
            await broadcast({"type": "message", "data": note})
            await broadcast({"type": "task", "data": task})
            return
        BUSY.add(agent_id)          # 同步占位，和上面的检查之间没有 await
        asyncio.create_task(_run_serial(task, agent_id))
    else:
        # 协作式：任务留在队列里，等它自己来取
        await broadcast({"type": "task", "data": task})


async def _run_serial(task: dict, agent_id: str) -> None:
    """占着 agent 跑完一条双工任务，然后看看队列里有没有排队的接着跑。"""
    try:
        await run_duplex(task, agent_id)
    finally:
        BUSY.discard(agent_id)
        # 排队期间调度器会跳过 duplex（它不当催办对象），所以得自己接手。
        # 只接一条：下一条 run 结束时会再接，保持严格串行。
        queued = db.queued_tasks_for(agent_id)
        if queued:
            nxt = queued[0]
            note = db.add_message(
                "me", "system", f"{agent_id} 空闲了，开始排队的任务。", nxt["id"]
            )
            await broadcast({"type": "message", "data": note})
            await dispatch(nxt, agent_id)


# ---------------------------------------------------------------- 调度器
SCHED = dict(DEFAULT_CFG["scheduler"])
SCHED.update(CFG.get("scheduler") or {})


def _cdp_alive(url: str) -> bool:
    """调试端口通不通。CDP 成员的「在线」就是这个端口的连通性。"""
    try:
        from urllib.parse import urlparse

        u = urlparse(url)
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except Exception:
        return False


async def scheduler_tick() -> None:
    """服务端作为自动化层：判离线、催办、超时改派。

    注意它做不到的事：唤醒一个没有入站接口的会话。
    所以对 WorkBuddy / Antigravity 只做"催"和"改派"，不做"叫醒"。
    """
    now = time.time()

    for a in db.agents():
        if a["status"] == "working":
            continue
        sess = SESSIONS.get(a["id"])
        # CDP 成员的「在线」不该看 last_seen：它们从来不主动上报心跳，
        # 只有派活时才会刷新。空闲五分钟就被标成「未连接」，而调试端口明明
        # 还开着 —— 面板上三个成员全灰，看着像整个链路断了。端口通就算在线。
        if getattr(sess, "mode", "") == "cdp":
            url = (getattr(sess, "cfg", None) or {}).get("cdp_url") or ""
            if url and _cdp_alive(url):
                if a["status"] == "offline":
                    db.set_agent(a["id"], "idle", "")
                    await broadcast({"type": "agents", "data": db.agents()})
                else:
                    db.set_agent(a["id"], None, None)   # 只刷新 last_seen
                continue
        last = a["last_seen"] or 0
        if last and now - last > SCHED["offline_after"] and a["status"] != "offline":
            db.set_agent(a["id"], "offline", "")
            await broadcast({"type": "agents", "data": db.agents()})

    # 凭据闲置太久 → 任务退回队列。
    #
    # 场景：会话 A 领了活却在干别的（或者领完就被关了），凭据一直攥着不放。
    # 以前只能等 stale_after（默认 30 分钟）判负，判负之后这条任务就废了。
    # 现在先退队列：任务还能被来取的人（通常正是本该干它的会话）接手。
    # 退回时凭据写成墓碑而不是清空——清空的话旧会话手里那张过期凭据会「复活」。
    claim_idle = float(SCHED.get("claim_idle", 900))
    for t in db.release_stale_claims(claim_idle):
        db.add_event(t.get("assignee"), t["id"], "claim_released",
                     {"after": int(claim_idle), "session": t.get("session") or ""})
        span = (f"{int(claim_idle // 60)} 分钟" if claim_idle >= 60
                else f"{int(claim_idle)} 秒")
        note = db.add_message(
            "me", "system",
            f"{t.get('assignee') or '成员'} 领走「{(t.get('prompt') or '')[:24]}」后 "
            f"{span}没有动静，任务已退回队列，等下一个来取。",
            t["id"],
        )
        await broadcast({"type": "message", "data": note})

    # 领走就再没回音的。协作式 agent 崩了、被关了、或者忘了 room_done，状态会一直
    # 停在 running；改派逻辑只看 queued，不会来救它。没有这道兜底，手机上看到的
    # 就是永远「运行中」——远控最怕的就是这种「看着在跑，其实早死了」。
    stale_after = float(SCHED.get("stale_after", 1800))
    for t in db.stale_running(stale_after):
        span = (f"{int(stale_after // 60)} 分钟" if stale_after >= 60
                else f"{int(stale_after)} 秒")
        why = f"领走后 {span}没有回音，判定失败"
        # 带上任务当前的凭据：调度器是「内部接管」，不是某个会话在交结果。
        # 不带的话会被 claim 那道闸拦下（claim_mismatch），任务永远判不了负。
        accepted, _ = db.finish_task(t["id"], t.get("assignee") or "", "failed",
                                     error=why, claim=t.get("claim"))
        if not accepted:
            continue
        db.add_event(t.get("assignee"), t["id"], "task_stale", {"after": int(stale_after)})
        note = db.add_message(
            "me", "system",
            f"{t.get('assignee') or '成员'} {why}。可以点重跑，或者改派给别人。",
            t["id"],
        )
        await broadcast({"type": "message", "data": note})
        await announce_task_end(t["id"], t.get("assignee") or "system", "failed", why,
                                seconds=now - float(t.get("ts") or now))
        log_note(f"任务 {t['id']} 超时判负（{t.get('assignee')}）", "WARNING")

    for t in db.queued_tasks(50):
        aid = t["assignee"]
        sess = SESSIONS.get(aid)
        if not sess or sess.kind == "duplex":
            continue
        age = now - t["ts"]

        if (SCHED.get("fallback") and aid != SCHED["fallback"]
                and age > SCHED["reassign_after"] and not db.has_event(t["id"], "reassigned")):
            target = SCHED["fallback"]
            db.set_task(t["id"], "queued", assignee=target)
            db.add_event(aid, t["id"], "reassigned", {"from": aid, "to": target})
            span = (f"{int(SCHED['reassign_after'] // 60)} 分钟"
                    if SCHED['reassign_after'] >= 60 else f"{int(SCHED['reassign_after'])} 秒")
            note = db.add_message(
                "me", "system",
                f"{aid} 超过 {span}没来领取，任务已改派给 {target}。",
                t["id"],
            )
            await broadcast({"type": "message", "data": note})
            await dispatch(db.get_task(t["id"]), target)
            continue

        if age > SCHED["nudge_after"] and not db.has_event(t["id"], "nudged"):
            db.add_event(aid, t["id"], "nudged", {"age": int(age)})
            note = db.add_message(
                "me", "system",
                f"任务仍在等 {aid} 领取（已 {int(age)} 秒）。打开它的会话调用 room_pull 就能拿到。",
                t["id"],
            )
            await broadcast({"type": "message", "data": note})


async def scheduler_loop() -> None:
    if not SCHED.get("enabled", True):
        return
    while True:
        await asyncio.sleep(max(2, int(SCHED.get("tick", 10))))
        try:
            await scheduler_tick()
        except Exception as exc:
            LOG.warning("调度器异常：%s", exc)
            log_note(f"调度器异常：{exc}", "ERROR")


@app.on_event("startup")
async def _start_scheduler() -> None:
    # 先算上一辈子的总账再开调度：进程被杀时正在跑的任务没有主人，状态会一直
    # 停在 running，手机上就是「执行中」，要等 30 分钟超时兜底才会变。重启本身
    # 就是「中断」，那就当场说清楚，别让人对着一个假死的气泡干等。
    orphans = db.orphans_on_boot("服务重启，任务被中断（可点重跑）")
    for t in orphans:
        note = db.add_message(
            "me", "system",
            f"{t.get('assignee') or '成员'} 的任务被中断了：服务重启，跑着的活没人收尾。"
            f"点重跑可以再来一次。",
            t["id"],
        )
        await broadcast({"type": "message", "data": note})
        await announce_task_end(t["id"], t.get("assignee") or "system", "failed",
                                t.get("error") or "服务重启，任务被中断",
                                seconds=time.time() - float(t.get("ts") or time.time()))
    if orphans:
        await broadcast({"type": "agents", "data": db.agents()})
        log_note(f"启动清账：{len(orphans)} 个上次没跑完的任务判负", "WARNING")
    asyncio.create_task(scheduler_loop())


# ---------------------------------------------------------------- 我发消息
@app.post("/api/send")
async def send(request: Request):
    auth(request)
    body = await request.json()
    content = (body.get("content") or "").strip()
    if not content:
        raise HTTPException(400, "empty")

    if content.lower() in ("yes", "y", "同意", "允许"):
        with db.conn() as c:
            row = c.execute("SELECT * FROM tasks WHERE status='blocked' ORDER BY ts DESC LIMIT 1").fetchone()
        if row:
            task = dict(row)
            # 批准要回到原目标。以前写死 codex，/w 的指令被拦之后再批准
            # 就跑错人了；现在 blocked 任务一开始就记着 assignee。
            target = task.get("assignee") or "codex"
            db.set_task(task["id"], "queued", assignee=target)
            note = db.add_message("me", "system",
                                  f"已批准执行（{target}）：{task['prompt'][:60]}", task["id"])
            await broadcast({"type": "message", "data": note})
            # 必须丢到后台：直接 await 会让这个 HTTP 请求一直挂到 agent 跑完
            # （最长就是 timeout，900 秒），手机端早就超时了。
            fresh = db.get_task(task["id"])
            asyncio.create_task(dispatch_bg(fresh, target))
            return {"ok": True, "approved": task["id"]}
        return {"ok": True, "approved": None}

    # 只有显式指定成员才算派活。普通发言只进房间，不建任务、不执行命令。
    # 以前无前缀会发给 auto_agents（默认三个），「交给全部」按钮也是这个意思——
    # 现在都取消：想让谁干活就明确说 /c /w /a。
    shown = content                 # 气泡保留前缀，一眼看出派给了谁
    targets: list[str] = []
    if content.startswith("/c "):
        targets, content = ["codex"], content[3:].strip()
    elif content.startswith("/w "):
        targets, content = ["workbuddy"], content[3:].strip()
    elif content.startswith("/a "):
        targets, content = ["antigravity"], content[3:].strip()

    if targets and not content:
        raise HTTPException(400, "指令不能为空")

    user_msg = db.add_message("me", "user", shown)
    await broadcast({"type": "message", "data": user_msg})

    if not targets:
        return {"ok": True, "tasks": []}

    # 权限模式：四档由 permissions.for_agent 决定，push 在 full 下也每次问。
    # 拦下来的指令先建 blocked 任务，再发一条 approval 消息，等人点允许/拒绝。
    target = targets[0]
    mode = permissions.for_agent(CFG, target)
    blocked, reason = permissions.should_block(content, mode)
    if blocked:
        task = db.create_task(content, target)
        db.set_task(task["id"], "blocked")
        meta = permissions.approval_message(content, reason, target, mode, task["id"])
        note = db.add_message("me", "approval",
                              f"{reason}\n{content[:120]}", task["id"],
                              meta=meta, fmt="approval")
        await broadcast({"type": "message",
                         "data": {**note, "meta": meta}})
        return {"ok": True, "blocked": task["id"], "approval": note["id"]}

    created = []
    for aid in targets:
        task = db.create_task(content, aid)
        created.append(task)
        # 必须丢后台：dispatch 里要 await sess.ensure()（连 CDP 调试端口），
        # 隧道慢或者 Chrome 卡住时这一步能拖到十几秒，直接 await 会让
        # POST /api/send 一直挂着不返回 —— 手机端 20 秒超时，界面就把
        # 已经广播出去的那条话标成「没发出去」，其实它早就进房间了。
        asyncio.create_task(dispatch_bg(task, aid))
    return {"ok": True, "tasks": created}


@app.post("/api/answer")
async def answer(request: Request):
    """回答 agent 的「选择题」。

    老格式 {"id", "choice": 序号} 仍然支持（旧版 App）。
    新格式 {"id", "choices": [序号...], "custom": "文字", "dismiss": bool}：
      - 单选传 choices 一项
      - 多选传多项
      - 自定义答案走 custom
      - 跳过不答走 dismiss:true
    回的是「答案收到没有」，不是「agent 跑完了」——答完它还在继续干活，
    结果照常走 chunk/final。所以这里必须立刻返回，不能 await 派发。
    """
    auth(request)
    body = await request.json()
    try:
        mid = int(body.get("id") or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "id 必须是整数")
    fut = PENDING_ANSWERS.get(mid)
    if fut is None or fut.done():
        raise HTTPException(409, "这条选择已经过期（agent 不在等它了）")

    if "choice" in body:
        try:
            answer_data = {"choice": int(body["choice"])}
        except (TypeError, ValueError):
            raise HTTPException(400, "choice 必须是整数")
    else:
        answer_data = {
            "choices": body.get("choices") or [],
            "custom": str(body.get("custom") or ""),
            "dismiss": bool(body.get("dismiss")),
        }
        if not answer_data["choices"] and not answer_data["custom"] and not answer_data["dismiss"]:
            raise HTTPException(400, "至少选一项、写自定义答案，或者明确跳过")
    fut.set_result(answer_data)
    return {"ok": True}


@app.post("/api/approve")
async def approve(request: Request):
    """批准/拒绝一条权限请求。

    body: {"id": <approval 消息 id>, "allow": true/false}
    批准后原来的 blocked 任务回到队列并派给原目标；拒绝则判失败，正文记下决定。
    和 /api/answer 一样立刻返回，不 await 派发（手机 20 秒会超时）。
    """
    auth(request)
    body = await request.json()
    try:
        mid = int(body.get("id") or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "id 必须是整数")
    allow = bool(body.get("allow"))
    with db.conn() as c:
        row = c.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
    if not row or row["kind"] != "approval" or row["fmt"] != "approval":
        raise HTTPException(404, "unknown approval")
    meta = json.loads(row["meta"] or "{}")
    tid = meta.get("task") or row["task_id"]
    task = db.get_task(tid) if tid else None
    if not task or task["status"] != "blocked":
        raise HTTPException(409, "这条审批已经处理过了")
    target = task.get("assignee") or meta.get("agent") or "codex"
    if allow:
        db.set_task(tid, "queued", assignee=target)
        text = f"已批准（{target}）：{task['prompt'][:80]}"
        db.add_event(target, tid, "approval_granted", {"mode": meta.get("mode")})
    else:
        db.finish_task(tid, target, "failed", error="用户拒绝了这条权限请求")
        text = f"已拒绝（{target}）：{task['prompt'][:80]}"
        db.add_event(target, tid, "approval_denied", {"mode": meta.get("mode")})
    db.set_message_content(mid, text, "plain",
                           meta={**meta, "decision": "allow" if allow else "deny"})
    await broadcast({"type": "final", "id": mid, "text": text, "fmt": "plain",
                     "steps": [], "task": tid, "agent": target, "status": "done"})
    if allow:
        fresh = db.get_task(tid)
        asyncio.create_task(dispatch_bg(fresh, target))
    return {"ok": True, "approved": allow, "task": tid}


# ---------------------------------------------------------------- agent 端
# ---------------------------------------------------------------- Provider 注册表
@app.get("/api/providers")
async def provider_registry(request: Request):
    """面板用：有哪些驱动、每个 agent 现在解析成哪个驱动、跑着哪个 adapter。"""
    auth(request)
    instances = INSTANCES.all()
    live = ADAPTERS.snapshot()
    return {
        "ok": True,
        "drivers": providers.drivers(),
        "instances": [
            {"agent": i.agent_id, "driver": i.driver_id, "label": i.label}
            for i in instances
        ],
        "adapters": live,
        "permissions": {a["id"]: permissions.for_agent(CFG, a["id"])
                        for a in db.agents()},
    }


# ---------------------------------------------------------------- 检查点 / 回滚
@app.get("/api/tasks/{tid}/checkpoint")
async def task_checkpoint(tid: str, request: Request):
    """这个 turn 改了什么。没有快照时返回 available=false，UI 别显示按钮。"""
    auth(request)
    task = db.get_task(tid)
    if not task:
        raise HTTPException(404, "unknown task")
    wd = CFG.get("workdir", "")
    before = task.get("checkpoint_before") or checkpoints.peek(wd, tid, "before")
    after = task.get("checkpoint_after") or checkpoints.peek(wd, tid, "after")
    return {
        "ok": True,
        "task": tid,
        "available": bool(before and after and checkpoints.available(wd)),
        "before": before,
        "after": after,
        "files": checkpoints.changed_files(wd, tid, "after") if before and after else [],
        "diff": checkpoints.diff(wd, tid, "after") if before and after else "",
    }


@app.post("/api/tasks/{tid}/rollback")
async def task_rollback(tid: str, request: Request):
    """把工作副本恢复到这个 turn 开始前。破坏性操作，调用方必须显式确认。"""
    auth(request)
    task = db.get_task(tid)
    if not task:
        raise HTTPException(404, "unknown task")
    ok, msg = checkpoints.rollback(CFG.get("workdir", ""), tid)
    if ok:
        db.set_checkpoint(tid, "after", "")
        db.add_event(None, tid, "task_rollback", {"to": task.get("checkpoint_before")})
        note = db.add_message("me", "system", f"已回滚任务 {tid} 的文件改动：{msg}", tid)
        await broadcast({"type": "message", "data": note})
    else:
        log_note(f"回滚 {tid} 失败：{msg}", "WARNING")
    return {"ok": ok, "message": msg}


@app.post("/api/tasks/{tid}/cancel")
async def task_cancel(tid: str, request: Request):
    """撤回一条还没开跑的任务。手机端长按消息就能用。

    只对排队中的有效。已经开始跑的那条撤不回来：服务端没有中断对方进程的
    能力（codex 的 app-server 在跑、Antigravity 在 IDE 里跑），把状态标成
    canceled 只是骗自己——活还在继续，下一条还会读到它的中间产物。与其给
    一个假的「已撤回」，不如当场说清楚，让人等它这一条结束。
    """
    auth(request)
    task = db.get_task(tid)
    if not task:
        raise HTTPException(404, "没有这个任务")
    status = str(task.get("status") or "")
    if status == "canceled":
        return {"ok": True, "status": "canceled", "already": True}
    if status in ("done", "failed"):
        raise HTTPException(409, "这条任务已经结束了，撤不回")
    if status == "running":
        raise HTTPException(409, "已经在跑了，撤不回来——等它这条结束")
    db.set_task(tid, "canceled")
    db.add_event(task.get("assignee"), tid, "canceled", {"by": "phone"})
    fresh = db.get_task(tid) or task
    note = db.add_message(
        "me", "system",
        f"已撤回排队中的任务：{(fresh.get('prompt') or '')[:60]}", tid)
    await broadcast({"type": "message", "data": note})
    await broadcast({"type": "task", "data": fresh})
    return {"ok": True, "status": "canceled"}


@app.post("/api/agents/{aid}/pull")
async def pull(aid: str, request: Request):
    auth(request)
    agent = next((a for a in db.agents() if a["id"] == aid), None)
    if not agent:
        raise HTTPException(404, "unknown agent")
    body = {}
    try:
        body = await request.json() or {}
    except Exception:
        pass
    session = str(body.get("session") or "")
    # 会话租约：一个身份同一时刻只允许一个活跃会话。
    #
    # 这一道必须拦在「读未读」之前——以前两个会话各拉各的，游标是共用的，
    # A 拉过一遍 B 就再也看不到那些消息，反过来 B 拉的时候 A 也丢。所以 busy
    # 的时候一条都不给，也让调用方一眼看出「不是没活，是这活现在不归我」。
    lease_ttl = float(SCHED.get("lease_ttl", 240))
    ok, holder = db.acquire_lease(aid, session, lease_ttl)
    if not ok:
        who = holder.get("session") or "(未知会话)"
        return {
            "ok": False,
            "busy": True,
            "agent": aid,
            "session": session,
            "holder": holder,
            "messages": [],
            "tasks": [],
            "peers": [a for a in db.agents() if a["id"] != aid],
            "events": db.recent_events(5),
            "hint": (f"{agent['name']} 这个身份正被另一个会话（{who}）占用，"
                     "本会话先不要领任务。等你确认那边已经收工，再 pull 一次；"
                     f"空闲 {int(lease_ttl)} 秒后会自动让出，也可以在那边主动 release。"),
        }
    db.set_agent(aid, "online", None)
    msgs = db.messages_since(agent["cursor"], 50)
    if msgs:
        db.bump_cursor(aid, msgs[-1]["id"])
    # 一次只领一条，并且领的时候就发一次性凭据。
    #
    # 以前这里是「查 queued → 全部改成 running → 返回」，一次最多给 5 条，
    # 而且没有「谁领的」这回事：同一台机器开着两个 WorkBuddy 会话时，
    # 任何一个都会把同一批任务领走，干完再把手上的结论随手交回来。
    # 现在同一个会话手里已经有一条 running 的，就只把这条还给它（附带原凭据），
    # 不再多领——一个人同一时刻只该盯一件事。
    held = db.holding_task(aid, session)
    if held:
        db.touch_claim(held["claim"])
        tasks = [held]
    else:
        tasks = db.claim_task(aid, session, 1)
    # 协作式任务在本地领走的那一刻打 before 快照——agent 可能马上就改文件了。
    # 已经领过的（held）不重复打，否则会盖掉真正干活前的状态。
    for t in tasks:
        if not t.get("checkpoint_before") and t.get("status") == "running":
            before = checkpoints.snapshot(CFG.get("workdir", ""), str(t["id"]), "before")
            db.set_checkpoint(str(t["id"]), "before", before)
            t["checkpoint_before"] = before
    return {
        "agent": aid,
        "session": session,
        "lease": {"session": holder.get("session"), "ttl": lease_ttl},
        "messages": msgs,
        "tasks": tasks,
        "peers": [a for a in db.agents() if a["id"] != aid],
        "events": db.recent_events(15),
    }


@app.post("/api/agents/{aid}/say")
async def say(aid: str, request: Request):
    auth(request)
    body = await request.json()
    text = (body.get("content") or "").strip()
    if not text:
        raise HTTPException(400, "empty")
    tid = body.get("task_id") or None
    claim = str(body.get("claim") or "")
    # 说话也是心跳：还在用这个身份，租约就别过期
    db.renew_lease(aid, str(body.get("session") or ""))
    if tid:
        task = db.get_task(tid)
        if not task:
            raise HTTPException(404, "没有这条任务")
        # 任务带了凭据就必须对上：另一个会话拿着自己的凭据来这条任务底下说话，
        # 就是「答非所问挂在别人问题下面」的来源。宁可不收，也不进房间。
        if task.get("claim") and task["claim"] != claim:
            raise HTTPException(
                409, f"凭据对不上：{tid} 现在不归你这个会话（先用 room_pull 领）")
        db.touch_claim(claim)
    else:
        # 没指名任务：如果手上正握着一条，就自动挂到它下面，别在房间外面飘着
        held = db.holding_task(aid, str(body.get("session") or ""))
        if held:
            tid = held["id"]
            db.touch_claim(held["claim"])
    msg = db.add_message(aid, "agent", text, tid)
    db.add_event(aid, tid, "message", {"chars": len(text)})
    await broadcast({"type": "message", "data": msg})
    return {"ok": True, "id": msg["id"], "task_id": tid}


@app.post("/api/agents/{aid}/status")
async def status(aid: str, request: Request):
    auth(request)
    body = await request.json()
    tid = body.get("task_id") or None
    claim = str(body.get("claim") or "")
    db.renew_lease(aid, str(body.get("session") or ""))
    if tid:
        task = db.get_task(tid)
        if task and task.get("claim") and task["claim"] != claim:
            raise HTTPException(409, f"凭据对不上：{tid} 不归你这个会话")
    db.touch_claim(claim)
    db.set_agent(aid, body.get("status") or "working", body.get("activity") or "")
    db.add_event(aid, tid, "status", {"activity": body.get("activity") or ""})
    await broadcast({"type": "agents", "data": db.agents()})
    return {"ok": True}


@app.post("/api/agents/{aid}/done")
async def done(aid: str, request: Request):
    auth(request)
    body = await request.json()
    tid = body.get("task_id")
    claim = str(body.get("claim") or "")
    result = body.get("result") or ""

    if not tid:
        # 老版本允许「不带任务直接交一句话」，那正是串会话的通道：另一个会话
        # 随手一句结论会以这个 agent 的名义进房间，看起来像是对上一条问题的回答。
        # 现在只认手上那条任务；手上没有任务就是没有要交的东西。
        held = db.holding_task(aid, str(body.get("session") or ""))
        if not held:
            raise HTTPException(
                409, "room_done 要带 task_id 和 claim（先用 room_pull 领任务）")
        tid, claim = held["id"], held["claim"]

    # 协作式任务交结果时打 after 快照。before 在 pull 时打；没有 before 就
    # 不打 after——缺一半的 diff 比没有 diff 更容易误导人。
    held_before = db.get_task(tid) or {}
    if held_before.get("checkpoint_before"):
        after = checkpoints.snapshot(CFG.get("workdir", ""), str(tid), "after")
        db.set_checkpoint(str(tid), "after", after)
    accepted, why = db.finish_task(tid, aid, "done", result=result, claim=claim)
    if why == "claim_mismatch":
        db.add_event(aid, tid, "claim_rejected", {})
        log_note(f"{aid} 拿错凭据交 {tid}，已拒收", "WARNING")
        raise HTTPException(
            409, f"凭据对不上：这条任务不是你领的，结果没有写进房间（任务仍归原会话）")

    # 交完就让位。另一个会话不该为了接下一件活干等 TTL——这也是「换会话干活」
    # 不用记什么命令的原因：手上没活，租约立刻空出来。
    if not db.holding_task(aid, str(body.get("session") or "")):
        db.release_lease(aid, str(body.get("session") or ""))
    msg = db.add_message(aid, "agent", result or "(完成，无输出)", tid)
    await broadcast({"type": "message", "data": msg})

    if not accepted:
        # 任务已经不归它了（改派给别人、或者别人先交了）。结果仍然留在房间里，
        # 看得见、能追；但状态不改，也不发「任务结束」——否则手机通知会互相打脸。
        db.add_event(aid, tid, "done_ignored", {"reason": why})
        note = db.add_message(
            "me", "system",
            f"{aid} 交回了任务 {tid} 的结果，但这条任务已不归它（{why}），"
            f"状态没有改。",
            tid,
        )
        await broadcast({"type": "message", "data": note})
        log_note(f"{aid} 的 {tid} 完成回执被忽略：{why}", "WARNING")
        return {"ok": False, "ignored": why, "id": msg["id"],
                "message": "任务已改派或已结束，结果只作为消息保留，任务状态没有改"}

    db.add_event(aid, tid, "task_done", {"chars": len(result)})
    db.set_agent(aid, "idle", "")
    await broadcast({"type": "agents", "data": db.agents()})
    await announce_task_end(tid, aid, "done", result)
    return {"ok": True, "id": msg["id"]}


@app.post("/api/agents/{aid}/release")
async def release(aid: str, request: Request):
    """主动让出这个身份（相当于「我今天不干了，另一个会话可以接手」）。

    只清自己的租约：另一个会话调它，released=false，什么也不会发生。
    """
    auth(request)
    agent = next((a for a in db.agents() if a["id"] == aid), None)
    if not agent:
        raise HTTPException(404, "unknown agent")
    body = {}
    try:
        body = await request.json() or {}
    except Exception:
        pass
    session = str(body.get("session") or "")
    ok = db.release_lease(aid, session)
    if ok:
        db.add_event(aid, None, "lease_released", {"session": session})
    return {"ok": True, "released": ok, "session": session,
            "holder": db.lease_holder(aid)}


@app.get("/api/health")
async def health():
    # 不返回统计/成员信息：这个接口被本机探活反复调用，不能带 token 参数
    return {"ok": True}


# ---------------------------------------------------------------- 桌面面板
panel_api.configure(
    db=db,
    base=BASE,
    cfg_path=CFG_PATH,
    auth=auth,
    apply_config=apply_config,
    dispatch=dispatch,
    broadcast=broadcast,
    live_cfg=lambda: CFG,
    tailnet_self=TS_AUTH.self_login,
    tailnet_dns=TS_AUTH.self_dns,
    tailnet_error=lambda: TS_AUTH.last_error,
    sessions=lambda: {k: getattr(v, "mode", v.kind) for k, v in SESSIONS.items()},
    logs=lambda: list(RING.buf),
    started_at=STARTED,
)
app.include_router(panel_api.router)
