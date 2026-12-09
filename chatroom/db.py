"""SQLite 存储层：消息、任务、agent 状态、事件流。

三张核心表对应三个需求：
  messages  —— 我说的话、agent 的回信，全部落库
  tasks     —— 每条指令的执行状态（排队/运行/完成/失败）
  events    —— agent 之间的"互相知道"：谁在什么时候干了什么
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from typing import Iterator

DB_PATH = os.environ.get("CHATROOM_DB") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "chatroom.db"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL NOT NULL,
    sender  TEXT NOT NULL,
    kind    TEXT NOT NULL,
    content TEXT NOT NULL,
    task_id TEXT,
    meta    TEXT,
    fmt     TEXT NOT NULL DEFAULT 'plain'
);
CREATE TABLE IF NOT EXISTS tasks (
    id       TEXT PRIMARY KEY,
    ts       REAL NOT NULL,
    prompt   TEXT NOT NULL,
    status   TEXT NOT NULL,
    assignee TEXT,
    result   TEXT,
    error    TEXT,
    updated  REAL,
    claim    TEXT,
    claimed_at REAL,
    session  TEXT
);
-- 产物只存元数据；文件本体在 artifacts/ 目录里，文件名就是 id。
-- 消息里只带 id，不带内容，WS 帧和重连重放都不会把文件再传一遍。
CREATE TABLE IF NOT EXISTS artifacts (
    id       TEXT PRIMARY KEY,
    ts       REAL NOT NULL,
    name     TEXT NOT NULL,
    mime     TEXT NOT NULL,
    size     INTEGER NOT NULL,
    kind     TEXT NOT NULL,
    task_id  TEXT,
    agent_id TEXT,
    path     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       REAL NOT NULL,
    agent_id TEXT,
    task_id  TEXT,
    type     TEXT NOT NULL,
    payload  TEXT
);
CREATE TABLE IF NOT EXISTS agent_state (
    id        TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    kind      TEXT NOT NULL,
    status    TEXT NOT NULL DEFAULT 'idle',
    activity  TEXT DEFAULT '',
    last_seen REAL,
    cursor    INTEGER DEFAULT 0,
    session_label TEXT DEFAULT '',
    lease_session TEXT DEFAULT '',
    lease_seen REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS devices (
    id         TEXT PRIMARY KEY,
    email      TEXT NOT NULL,
    label      TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created    REAL NOT NULL,
    last_seen  REAL,
    revoked    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pair_codes (
    code    TEXT PRIMARY KEY,
    created REAL NOT NULL,
    expires REAL NOT NULL,
    used    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS kv (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_id ON messages(id);
CREATE INDEX IF NOT EXISTS idx_ev_id ON events(id);
"""

AGENTS = [
    ("codex", "Codex", "push"),
    ("workbuddy", "WorkBuddy", "pull"),
    ("antigravity", "Antigravity", "pull"),
]


@contextmanager
def conn() -> Iterator[sqlite3.Connection]:
    """用完即关。

    之前直接返回 Connection，`with conn() as c` 只提交不关闭——sqlite3 的
    上下文管理器不管 close，长期跑下来每次都漏一个文件句柄，最后会报
    "too many open files"。这里包一层，异常也保证关掉。
    """
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(agent_state)")}
        if "session_label" not in cols:
            c.execute("ALTER TABLE agent_state ADD COLUMN session_label TEXT DEFAULT ''")
        # 老库补列：会话租约（见 acquire_lease 的注释）。
        # claim 解决了「结果交到别人任务上」，但拦不住「另一个会话本来就不该领这条活，
        # 却偏偏领走了」——那种情况下凭据是它自己领的，交上来照样合法。
        # 租约把粒度再收一层：一个身份同一时刻只允许一个活跃会话。
        for col, ddl in (("lease_session", "ALTER TABLE agent_state ADD COLUMN lease_session TEXT DEFAULT ''"),
                         ("lease_seen", "ALTER TABLE agent_state ADD COLUMN lease_seen REAL DEFAULT 0")):
            if col not in cols:
                c.execute(ddl)
        # 老库补列：fmt 标记 content 的格式（markdown / plain）。
        # content 本身的语义从这一版起钉死——**永远存上游给的原文**，
        # 不做任何渲染或截断。渲染是客户端的事，存下来之前不动它。
        mcols = {r["name"] for r in c.execute("PRAGMA table_info(messages)")}
        if "fmt" not in mcols:
            c.execute("ALTER TABLE messages ADD COLUMN fmt TEXT NOT NULL DEFAULT 'plain'")
        # 老库补列：任务持有凭据。
        #
        # 背景（2026-12-08 会话串了）：任务只按「人」分派（assignee=workbuddy），
        # 同一台机器上开着两个 WorkBuddy 会话时，任何一个 room_pull 都能把活领走，
        # 干完再随手把手上那份结论交回来——于是「以后发版要三段齐发」这条任务
        # 收到的是另一个会话「解压 project_work」的结果。
        # claim 是领取时发的一次性凭据：交回结果时必须原样带回，对不上就拒收。
        # session 记「是哪个会话领的」，只有一个进程内自增/随机串，够区分同机多会话。
        tcols = {r["name"] for r in c.execute("PRAGMA table_info(tasks)")}
        for col, ddl in (("claim", "ALTER TABLE tasks ADD COLUMN claim TEXT"),
                         ("claimed_at", "ALTER TABLE tasks ADD COLUMN claimed_at REAL"),
                         ("session", "ALTER TABLE tasks ADD COLUMN session TEXT"),
                         # turn 检查点：git 隐藏引用名（见 checkpoints.py）。
                         # 存引用名而不是 commit sha，回滚时 rev-parse 一次即可，
                         # 也方便 gc 后判断「快照已经没了」。
                         ("checkpoint_before", "ALTER TABLE tasks ADD COLUMN checkpoint_before TEXT"),
                         ("checkpoint_after", "ALTER TABLE tasks ADD COLUMN checkpoint_after TEXT")):
            if col not in tcols:
                c.execute(ddl)
        for aid, name, kind in AGENTS:
            c.execute(
                "INSERT OR IGNORE INTO agent_state(id,name,kind,status,activity,last_seen,cursor)"
                " VALUES(?,?,?,'idle','',?,0)",
                (aid, name, kind, time.time()),
            )


def add_message(sender: str, kind: str, content: str, task_id: str | None = None,
                meta: dict | None = None, fmt: str = "plain") -> dict:
    now = time.time()
    with conn() as c:
        cur = c.execute(
            "INSERT INTO messages(ts,sender,kind,content,task_id,meta,fmt) VALUES(?,?,?,?,?,?,?)",
            (now, sender, kind, content, task_id, json.dumps(meta or {}, ensure_ascii=False), fmt),
        )
        mid = cur.lastrowid
    return {"id": mid, "ts": now, "sender": sender, "kind": kind, "content": content,
            "task_id": task_id, "fmt": fmt}


def set_message_content(mid: int, content: str, fmt: str = "plain",
                        meta: dict | None = None) -> None:
    """把流式占位消息补成最终内容。

    fmt 一起写：否则前端只能靠猜（比如看有没有 ```）来判断要不要渲染，
    猜错的后果是把一段带反引号的普通文本当代码块渲染。
    """
    with conn() as c:
        if meta is None:
            c.execute("UPDATE messages SET content=?, fmt=? WHERE id=?", (content, fmt, mid))
        else:
            c.execute("UPDATE messages SET content=?, fmt=?, meta=? WHERE id=?",
                      (content, fmt, json.dumps(meta, ensure_ascii=False), mid))


def messages_since(since_id: int, limit: int = 100) -> list:
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM messages WHERE id > ? ORDER BY id ASC LIMIT ?", (since_id, limit)
        ).fetchall()
    return [dict(r) for r in rows]


def recent_messages(limit: int = 60) -> list:
    with conn() as c:
        rows = c.execute("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in reversed(rows)]


def add_artifact(meta: dict) -> dict:
    with conn() as c:
        c.execute(
            "INSERT INTO artifacts(id,ts,name,mime,size,kind,task_id,agent_id,path) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (meta["id"], meta["ts"], meta["name"], meta["mime"], meta["size"],
             meta["kind"], meta.get("task_id"), meta.get("agent_id"), meta["path"]),
        )
    return meta


def get_artifact(aid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM artifacts WHERE id=?", (aid,)).fetchone()
    return dict(r) if r else None


def list_artifacts(limit: int = 50, task_id: str | None = None) -> list:
    with conn() as c:
        if task_id:
            rows = c.execute(
                "SELECT * FROM artifacts WHERE task_id=? ORDER BY ts DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM artifacts ORDER BY ts DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(r) for r in rows]


def remove_artifact(aid: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM artifacts WHERE id=?", (aid,))


def messages_before(before_id: int, limit: int = 60) -> tuple[list, bool]:
    """取 id 小于 before_id 的更早消息，按时间正序返回，附「还有没有更早的」。

    用 id 当游标而不是 offset：翻历史的时候房间还在收新消息，
    offset 会被插进来的新行顶得重复/漏项，id 不会。
    多取一条来判断 has_more，省一次 COUNT 查询。
    """
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM messages WHERE id < ? ORDER BY id DESC LIMIT ?",
            (before_id, limit + 1),
        ).fetchall()
    has_more = len(rows) > limit
    return [dict(r) for r in reversed(rows[:limit])], has_more


def create_task(prompt: str, assignee: str | None) -> dict:
    tid = time.strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(3).hex()
    now = time.time()
    with conn() as c:
        c.execute(
            "INSERT INTO tasks(id,ts,prompt,status,assignee,updated) VALUES(?,?,?,?,?,?)",
            (tid, now, prompt, "queued", assignee, now),
        )
    add_event(None, tid, "task_created", {"prompt": prompt, "assignee": assignee})
    return {"id": tid, "ts": now, "prompt": prompt, "status": "queued", "assignee": assignee}


def set_checkpoint(tid: str, phase: str, commit_sha: str | None) -> None:
    """记下这个 turn 的快照 commit。commit_sha=None 表示这个仓库不支持快照。"""
    col = "checkpoint_before" if phase == "before" else "checkpoint_after"
    with conn() as c:
        c.execute(f"UPDATE tasks SET {col}=? WHERE id=?", (commit_sha or "", tid))


def set_task(tid: str, status: str, result: str | None = None, error: str | None = None, assignee: str | None = None) -> None:
    with conn() as c:
        if assignee is not None:
            c.execute("UPDATE tasks SET status=?,result=COALESCE(?,result),error=COALESCE(?,error),assignee=?,updated=? WHERE id=?",
                      (status, result, error, assignee, time.time(), tid))
        else:
            c.execute("UPDATE tasks SET status=?,result=COALESCE(?,result),error=COALESCE(?,error),updated=? WHERE id=?",
                      (status, result, error, time.time(), tid))


def get_task(tid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    return dict(r) if r else None


# 这几个状态不再接受新的结果。blocked 不在里面：它是「等人批准」，批准后还会继续跑。
_TERMINAL = ("done", "failed", "canceled")


def finish_task(tid: str, agent_id: str, status: str,
                result: str | None = None, error: str | None = None,
                claim: str | None = None) -> tuple[bool, str]:
    """交结果。只有「当前负责人」能改任务状态，返回 (是否采纳, 原因)。

    为什么不能直接 set_task：任务会被改派（手动点改派、或者超时转给兜底成员），
    而原执行者手里那一份迟早也会跑完并把结果交回来。直接覆盖的话最后写的人赢——
    改派方拿到的是一份属于上一个人的结论，同一件事还会被通知两次。
    所以在写之前先过这道闸：负责人对不上、或者已经在终态，就只留消息、不改状态。

    claim 是第二道闸，拦的是另一类错：同一台机器上开着两个同名会话
    （比如两个 WorkBuddy），A 领了任务，B 把手上无关的结论交过来。
    任务上有凭据、交上来的对不上，就一律不采纳——这类结果连消息都不该进房间，
    否则手机上就是一句答非所问的话挂在别人的问题下面。
    走推送通道（codex）的任务没有凭据，claim 传 None 照旧放行。
    """
    with conn() as c:
        r = c.execute("SELECT status, assignee, claim FROM tasks WHERE id=?", (tid,)).fetchone()
        if not r:
            return False, "no_such_task"
        cur_status, cur_assignee, cur_claim = r["status"], r["assignee"], r["claim"]
        if cur_claim and cur_claim != (claim or ""):
            return False, "claim_mismatch"
        if cur_status in _TERMINAL:
            if cur_assignee == agent_id:
                return False, f"already_{cur_status}"
            return False, f"superseded_by_{cur_assignee}"
        if cur_assignee and cur_assignee != agent_id:
            return False, f"reassigned_to_{cur_assignee}"
        c.execute(
            "UPDATE tasks SET status=?,result=COALESCE(?,result),error=COALESCE(?,error),updated=? "
            "WHERE id=?",
            (status, result, error, time.time(), tid),
        )
    return True, ""


def orphans_on_boot(reason: str) -> list:
    """服务刚起来时，把上一辈子没收尾的任务一次算清。

    派活的「状态」全在进程内存里：dispatch_bg 的 coroutine、驱动的 socket、
    pending 的回复回调。进程一死（升级重启、崩了、被 kill），这些任务就没有
    任何主人了 —— 既不会变 done，也不会变 failed，只能等 stale_after（默认
    30 分钟）那道超时兜底。这半小时里手机上看到的是「执行中」，人分不清是
    还在跑还是早就死了，远控最怕这种假死。

    所以启动时先算总账：状态还是 running 的一律判负并说明原因；派活时插的
    那条空「流式占位」消息也补一句话，否则手机上是一个空白的空气泡。
    """
    now = time.time()
    out: list = []
    with conn() as c:
        for r in c.execute("SELECT * FROM tasks WHERE status='running'").fetchall():
            t = dict(r)
            c.execute(
                "UPDATE tasks SET status='failed',error=?,updated=? WHERE id=? AND status='running'",
                (reason, now, t["id"]),
            )
            t["status"] = "failed"
            t["error"] = reason
            out.append(t)
            for m in c.execute(
                "SELECT id,meta FROM messages WHERE task_id=? AND content=''", (t["id"],)
            ).fetchall():
                try:
                    meta = json.loads(m["meta"] or "{}")
                except ValueError:
                    meta = {}
                meta["stream"] = False
                c.execute(
                    "UPDATE messages SET content=?,fmt='plain',meta=? WHERE id=?",
                    ("（服务重启，这条回复中断了）", json.dumps(meta, ensure_ascii=False), m["id"]),
                )
    return out


def stale_running(seconds: float) -> list:
    """领走太久、又没有回音的任务。

    协作式 agent 拿走任务后如果崩了、被关了、或者压根没再调 room_done，
    状态会一直停在 running。没有这道兜底，手机上看就是永远「运行中」，
    而且改派逻辑只处理 queued，永远不会来救它。
    """
    cutoff = time.time() - seconds
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM tasks WHERE status='running' AND COALESCE(updated, ts) < ? "
            "ORDER BY ts ASC LIMIT 20",
            (cutoff,),
        ).fetchall()
    return [dict(r) for r in rows]


def queued_tasks_for(agent: str, limit: int = 5) -> list:
    """只给「还没被取走」的任务。

    之前把 running 也带上了，协作式 agent 每次 room_pull 都会拿到同一条，
    于是同一条指令被重复执行。取走时由调用方改成 running。
    """
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM tasks WHERE assignee=? AND status='queued' ORDER BY ts ASC LIMIT ?",
            (agent, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def claim_task(agent: str, session: str = "", limit: int = 1) -> list:
    """领取任务并当场发一张一次性凭据（claim）。

    为什么领取和发凭据必须在同一处：`pull` 以前是「先查 queued、再由调用方
    改成 running」，中间隔着一次 HTTP 往返。同一台机器上开着两个会话时，
    两条 pull 可以查到同一批 queued——谁最后写谁算，另一条就带着过期的
    认知继续干。这里用 `UPDATE ... WHERE status='queued'` 的 rowcount 判胜负，
    只有一个会话能拿到。

    返回的每条任务里带 claim：交回结果（say / done / status）必须原样带回，
    服务端拿它核对「这条任务现在归不归你」。凭据不匹配就什么都不写。
    """
    now = time.time()
    out: list = []
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM tasks WHERE assignee=? AND status='queued' ORDER BY ts ASC LIMIT ?",
            (agent, limit),
        ).fetchall()
        for r in rows:
            token = secrets.token_hex(8)
            cur = c.execute(
                "UPDATE tasks SET status='running', claim=?, claimed_at=?, session=?, updated=? "
                "WHERE id=? AND status='queued'",
                (token, now, session or None, now, r["id"]),
            )
            if cur.rowcount != 1:
                continue          # 被别的会话抢先领走了，跳过
            t = dict(r)
            t.update(status="running", claim=token, claimed_at=now,
                     session=session or None, assignee=agent)
            out.append(t)
    for t in out:
        add_event(agent, t["id"], "task_claimed", {"session": session or ""})
    return out


def task_by_claim(agent: str, claim: str) -> dict | None:
    """凭据换任务。对不上就是 None——调用方据此拒收，别再退化成「只要 task_id 对就收」。"""
    if not claim:
        return None
    with conn() as c:
        r = c.execute(
            "SELECT * FROM tasks WHERE claim=? AND assignee=?", (claim, agent)
        ).fetchone()
    return dict(r) if r else None


def holding_task(agent: str, session: str) -> dict | None:
    """这个会话当前手里那条任务（还没有凭据的话不算）。"""
    with conn() as c:
        if session:
            r = c.execute(
                "SELECT * FROM tasks WHERE assignee=? AND session=? AND status='running' "
                "AND claim IS NOT NULL ORDER BY ts DESC LIMIT 1",
                (agent, session),
            ).fetchone()
        else:
            r = c.execute(
                "SELECT * FROM tasks WHERE assignee=? AND status='running' "
                "AND claim IS NOT NULL ORDER BY ts DESC LIMIT 1",
                (agent,),
            ).fetchone()
    return dict(r) if r else None


def touch_claim(claim: str) -> None:
    """心跳：只要还在用这张凭据说话，就不算「领了不干」。"""
    if not claim:
        return
    with conn() as c:
        c.execute("UPDATE tasks SET claimed_at=? WHERE claim=?", (time.time(), claim))


def release_stale_claims(seconds: float) -> list:
    """凭据闲置太久 → 任务退回队列。

    以前只有 stale_running 那道超时（默认 30 分钟才判负），而且判负之后任务
    就废了。协作式 agent 领了任务却去干别的活时，任务既不该一直算「执行中」，
    也不该直接判死——退回队列，下一个来取的人（很可能就是本该干它的那个会话）
    还能接着做。
    """
    cutoff = time.time() - seconds
    out: list = []
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM tasks WHERE status='running' AND claim IS NOT NULL "
            "AND COALESCE(claimed_at, updated, ts) < ?",
            (cutoff,),
        ).fetchall()
        for r in rows:
            cur = c.execute(
                "UPDATE tasks SET status='queued', claim=?, claimed_at=NULL, session=NULL, "
                "updated=? WHERE id=? AND status='running'",
                # 墓碑而不是 NULL：清成 NULL 的话，原会话手里那张过期凭据会「复活」
                # （finish_task 只在 claim 非空时校验），它下次随手一交又盖上来了。
                ("released:" + secrets.token_hex(4), time.time(), r["id"]),
            )
            if cur.rowcount == 1:
                out.append(dict(r))
    return out


# ---------------------------------------------------------------- 会话租约
#
# claim 管的是「结果能不能交到这条任务上」，管不了「这条任务该不该由你来领」。
# 2026-12-08 真事：同一台机器开着两个 WorkBuddy 会话，一个在解压 project_work，
# 一个在改发版流水线。发版那条任务被解压那个会话领走了——凭据是它自己领的，
# 交上来完全合法，claim 拦不住。手机上看到的就是一句答非所问的话。
#
# 所以再加一层：**一个身份同一时刻只允许一个活跃会话**。
# 判活有两条依据，缺一不可：
#   1. 手上还握着 running 任务（claim 非空）→ 它就是在干活，不看时间；
#      这条保证了「A 干一件十分钟的活，B 半路插进来抢新任务」也拦得住。
#   2. 没有活的时候按 TTL 过期（默认 4 分钟），让换会话不用等太久。
# 租约只拦 pull（领任务这个入口）；say / done / status 仍由 claim 把关——
# 老客户端（2.6.36 及以前）不带 session，照旧能说完手里那条活。


def _lease_key(session: str) -> str:
    """不带 session 的调用方（老客户端、手工 CLI）共用一个键 "~"。

    这样它们之间不算「两个会话」（区分不了，也没法区分），但会被正在干活的
    新会话挡住，不会反过来把人家踢掉。
    """
    return session or "~"


def _working_session(c, agent: str) -> str:
    """这个身份下、正握着 running 任务的会话（多个的话取最新的）。"""
    r = c.execute(
        "SELECT session FROM tasks WHERE assignee=? AND status='running' AND claim IS NOT NULL "
        "AND claim NOT LIKE 'released:%' AND session IS NOT NULL AND session<>'' "
        "ORDER BY COALESCE(claimed_at, ts) DESC LIMIT 1",
        (agent,),
    ).fetchone()
    return (r["session"] if r else "") or ""


def acquire_lease(agent: str, session: str, ttl: float) -> tuple[bool, dict]:
    """拿租约。返回 (是否拿到, 占着的那个人)。

    拿不到不是错误——是「这个身份正被别人用着」，调用方据此返回 busy，
    并且**不要消费未读消息**（否则两个会话互相吃对方的消息）。
    """
    now = time.time()
    key = _lease_key(session)
    with conn() as c:
        row = c.execute(
            "SELECT lease_session, lease_seen, status, activity, last_seen "
            "FROM agent_state WHERE id=?", (agent,)
        ).fetchone()
        if not row:
            return False, {}
        holder = row["lease_session"] or ""
        seen = row["lease_seen"] or 0
        working = _working_session(c, agent)
        info = {
            "session": holder or working,
            "since": seen,
            "activity": row["activity"] or "",
            "working": bool(working),
        }
        if working and working != key:
            return False, info            # 别人手里有活，等多久都不让
        if holder and holder != key and now - seen < ttl:
            return False, info            # 空闲但还没过期
        c.execute(
            "UPDATE agent_state SET lease_session=?, lease_seen=? WHERE id=?",
            (key, now, agent),
        )
    return True, {"session": key, "since": now}


def renew_lease(agent: str, session: str) -> bool:
    """心跳：只有持有者能续。别人续不动，免得把租约「抢」过去。"""
    key = _lease_key(session)
    with conn() as c:
        cur = c.execute(
            "UPDATE agent_state SET lease_seen=? WHERE id=? AND lease_session=?",
            (time.time(), agent, key),
        )
    return cur.rowcount == 1


def release_lease(agent: str, session: str) -> bool:
    """主动让出。只清自己的，别人的清不掉。"""
    key = _lease_key(session)
    with conn() as c:
        cur = c.execute(
            "UPDATE agent_state SET lease_session='', lease_seen=0 "
            "WHERE id=? AND lease_session=?", (agent, key),
        )
    return cur.rowcount == 1


def lease_holder(agent: str) -> dict:
    """面板/诊断用：现在谁占着这个身份。"""
    with conn() as c:
        r = c.execute(
            "SELECT lease_session, lease_seen FROM agent_state WHERE id=?", (agent,)
        ).fetchone()
    return {"session": (r["lease_session"] if r else "") or "",
            "since": (r["lease_seen"] if r else 0) or 0}


def queued_tasks(limit: int = 50) -> list:

    with conn() as c:
        rows = c.execute(
            "SELECT * FROM tasks WHERE status IN ('queued','running') ORDER BY ts ASC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def recent_tasks(limit: int = 100, status: str | None = None) -> list:
    """面板用：按状态筛最近任务，新的在前。"""
    with conn() as c:
        if status:
            rows = c.execute(
                "SELECT * FROM tasks WHERE status=? ORDER BY ts DESC LIMIT ?", (status, limit)
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM tasks ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def task_counts() -> dict:
    """面板用：每个状态各有多少条。"""
    with conn() as c:
        rows = c.execute("SELECT status, COUNT(*) n FROM tasks GROUP BY status").fetchall()
    counts = {r["status"]: r["n"] for r in rows}
    for s in ("queued", "running", "done", "failed", "blocked", "canceled"):
        counts.setdefault(s, 0)
    return counts


def has_event(task_id: str, etype: str) -> bool:
    with conn() as c:
        r = c.execute(
            "SELECT 1 FROM events WHERE task_id=? AND type=? LIMIT 1", (task_id, etype)
        ).fetchone()
    return r is not None


def add_event(agent_id: str | None, task_id: str | None, etype: str, payload: dict | None = None) -> dict:
    now = time.time()
    with conn() as c:
        cur = c.execute(
            "INSERT INTO events(ts,agent_id,task_id,type,payload) VALUES(?,?,?,?,?)",
            (now, agent_id, task_id, etype, json.dumps(payload or {}, ensure_ascii=False)),
        )
        eid = cur.lastrowid
    return {"id": eid, "ts": now, "agent_id": agent_id, "task_id": task_id, "type": etype, "payload": payload or {}}


def recent_events(limit: int = 30) -> list:
    with conn() as c:
        rows = c.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in reversed(rows):
        d = dict(r)
        try:
            d["payload"] = json.loads(d.get("payload") or "{}")
        except Exception:
            d["payload"] = {}
        out.append(d)
    return out


def set_agent(agent_id: str, status: str | None = None, activity: str | None = None,
              session_label: str | None = None) -> None:
    with conn() as c:
        c.execute(
            "UPDATE agent_state SET status=COALESCE(?,status), activity=COALESCE(?,activity),"
            " session_label=COALESCE(?,session_label), last_seen=? WHERE id=?",
            (status, activity, session_label, time.time(), agent_id),
        )


def bump_cursor(agent_id: str, msg_id: int) -> None:
    with conn() as c:
        c.execute("UPDATE agent_state SET cursor=MAX(cursor,?), last_seen=? WHERE id=?",
                  (msg_id, time.time(), agent_id))


def agents() -> list:
    with conn() as c:
        rows = c.execute("SELECT * FROM agent_state ORDER BY rowid").fetchall()
    return [dict(r) for r in rows]


def stats() -> dict:
    with conn() as c:
        m = c.execute("SELECT COUNT(*) n FROM messages").fetchone()["n"]
        t = c.execute("SELECT COUNT(*) n FROM tasks").fetchone()["n"]
        e = c.execute("SELECT COUNT(*) n FROM events").fetchone()["n"]
    return {"messages": m, "tasks": t, "events": e}


# ---------------------------------------------------------------- 设备配对
_PAIR_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_PAIR_ENFORCED = "pairing_enforced"


def kv_get(key: str, default: str = "") -> str:
    with conn() as c:
        row = c.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    return str(row["v"]) if row else default


def kv_set(key: str, value: str) -> None:
    with conn() as c:
        c.execute(
            "INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (key, value),
        )


def create_pair_code(ttl: int = 300) -> tuple[str, float]:
    """生成一次性配对码。只在服务端本机面板能调。"""
    import secrets

    code = "".join(secrets.choice(_PAIR_ALPHABET) for _ in range(8))
    now = time.time()
    with conn() as c:
        c.execute(
            "INSERT INTO pair_codes(code, created, expires, used) VALUES(?,?,?,0)",
            (code, now, now + ttl),
        )
    return code, now + ttl


def consume_pair_code(code: str) -> bool:
    """原子地核销一个码：过期 / 已用 / 不存在都返回 False。"""
    if not code:
        return False
    with conn() as c:
        cur = c.execute(
            "UPDATE pair_codes SET used=1 WHERE code=? AND used=0 AND expires>?",
            (code.strip().upper(), time.time()),
        )
        return cur.rowcount == 1


def _hash_token(token: str) -> str:
    import hashlib

    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def add_device(email: str, label: str, token: str) -> str:
    """落库的是哈希，数据库泄露也还原不出设备令牌。"""
    import secrets

    did = secrets.token_hex(8)
    with conn() as c:
        c.execute(
            "INSERT INTO devices(id,email,label,token_hash,created,revoked) "
            "VALUES(?,?,?,?,?,0)",
            (did, email, label or "手机", _hash_token(token), time.time()),
        )
        # 第一次配对成功就永久立规矩：以后谁来都必须带设备令牌，
        # 哪怕管理员把设备全撤销了也不回到「随便进」的状态。
        c.execute(
            "INSERT INTO kv(k,v) VALUES(?,'1') ON CONFLICT(k) DO UPDATE SET v='1'",
            (_PAIR_ENFORCED,),
        )
    return did


def verify_device_token(token: str) -> str | None:
    """返回设备所属邮箱；令牌无效或已撤销返回 None。"""
    if not token:
        return None
    with conn() as c:
        row = c.execute(
            "SELECT email FROM devices WHERE token_hash=? AND revoked=0",
            (_hash_token(token),),
        ).fetchone()
        if not row:
            return None
        c.execute("UPDATE devices SET last_seen=? WHERE token_hash=?",
                  (time.time(), _hash_token(token)))
        return str(row["email"])


def pairing_required() -> bool:
    """是否必须带设备令牌。

    注意这里**不能**用「有没有未撤销的设备」来判断：管理员把最后一台设备
    撤销之后，那个条件会变回假，于是所有人又能直接进来——撤销动作反而
    把门打开了。所以用 kv 里的永久标记，只有显式的 reset_pairing() 才清。
    """
    if kv_get(_PAIR_ENFORCED) == "1":
        return True
    with conn() as c:
        row = c.execute("SELECT 1 FROM devices WHERE revoked=0 LIMIT 1").fetchone()
    return row is not None


def list_devices() -> list[dict]:
    with conn() as c:
        rows = c.execute(
            "SELECT id,email,label,created,last_seen,revoked FROM devices "
            "ORDER BY created DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def revoke_device(did: str) -> None:
    with conn() as c:
        c.execute("UPDATE devices SET revoked=1 WHERE id=?", (did,))


def reset_pairing() -> None:
    """彻底回到「还没配过对」的状态。

    这是唯一能解除强制配对的入口，必须由本机面板显式点。清空设备记录和
    未用的配对码，同时把 kv 标记删掉——否则重新开启后老令牌还能用。
    """
    with conn() as c:
        c.execute("DELETE FROM devices")
        c.execute("DELETE FROM pair_codes")
        c.execute("DELETE FROM kv WHERE k=?", (_PAIR_ENFORCED,))
