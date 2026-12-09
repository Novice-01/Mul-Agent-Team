"""codex 的 rollout 文件 —— 投递式通道的回复出口。

`codex queue` 是单向的：它只回一句「已排队」，回复不会回到 stdout。codex 把
每一轮都追加到

    ~/.codex/sessions/YYYY/MM/DD/rollout-<开始时间>-<thread-id>.jsonl

所以投递式通道的做法是：先记账 → 再投递 → 然后盯着这个文件的新增行，读到
`task_complete` 就算这一轮结束。本模块只负责「定位 + 增量读 + 拆事件」，
不掺任何会话逻辑，方便单独测。

事件形状（codex-cli 0.171 实测）：

    {"type":"session_meta","payload":{...}}
    {"type":"event_msg","payload":{"type":"task_started",...}}
    {"type":"response_item","payload":{"type":"message","role":"assistant",
                                       "content":[{"type":"input_text","text":"..."}]}}
    {"type":"event_msg","payload":{"type":"task_complete",
                                   "last_agent_message":"...","error":{...}}}

注意两点：
  * 行是「边跑边追加」的，随时可能读到半行。只消费到最后一个换行之前的部分，
    剩下的留给下一次读——半行 JSON 解析必然失败，扔了又会丢正文。
  * 一轮里 assistant 消息可能不止一条（调工具前后各一段），所以正文按段落
    累积而不是覆盖。
"""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # Windows 没有 fcntl：锁探测退化成「查不到锁」，不影响派活
    fcntl = None

import json
import os
import sqlite3
import subprocess


def codex_home() -> str:
    return os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")


def sessions_root() -> str:
    """codex 的会话根目录。允许用 CODEX_HOME 指走，测试里就不用碰真目录。"""
    return os.path.join(codex_home(), "sessions")


def find(thread_id: str, root: str | None = None) -> str | None:
    """按 thread id 找那个 rollout 文件。

    文件名是 `rollout-2026-12-05T00-28-19-<thread-id>.jsonl`，以 id 结尾，
    所以只比后缀就够，不用解析日期目录。
    """
    tid = (thread_id or "").strip()
    if not tid:
        return None
    root = root or sessions_root()
    if not os.path.isdir(root):
        return None
    suffix = f"{tid}.jsonl"
    newest = None
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not name.endswith(suffix):
                continue
            path = os.path.join(dirpath, name)
            if newest is None or os.path.getmtime(path) > os.path.getmtime(newest):
                newest = path
    return newest


def message_text(payload: dict) -> str:
    """从一条 message 里把正文抠出来（content 是个数组，可能多段）。"""
    parts = []
    for c in payload.get("content") or []:
        if isinstance(c, dict):
            t = c.get("text")
            if isinstance(t, str) and t:
                parts.append(t)
        elif isinstance(c, str) and c:
            parts.append(c)
    return "\n".join(parts).strip()


def queue_db() -> str:
    return os.path.join(codex_home(), "queue_1.sqlite")


def pending(thread_id: str) -> int:
    """这条会话在 codex 队列里还挂着几条没被接手。

    「投了但没人接」和「投了正在跑」在外面看起来一样（都是没回复），
    区别只在队列里那条还在不在。服务端拿它做诊断，用户就不用猜。
    """
    path = queue_db()
    if not thread_id or not os.path.exists(path):
        return 0
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        try:
            row = conn.execute(
                "SELECT count(*) FROM queued_items WHERE thread_id=?", (thread_id,)
            ).fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def drop_pending(thread_id: str) -> int:
    """清掉这条会话残留的排队项，返回删掉几条。

    上一次投递如果没人接手（桌面版关着、daemon 被停），那条会一直躺在
    queue_1.sqlite 里。下次再投时它会被一并执行——用户会看到自己没发过的
    话被跑一遍。投递前先清干净，是服务端该做的事。
    """
    path = queue_db()
    if not thread_id or not os.path.exists(path):
        return 0
    try:
        conn = sqlite3.connect(path, timeout=5)
        try:
            cur = conn.execute("DELETE FROM queued_items WHERE thread_id=?", (thread_id,))
            conn.commit()
            return cur.rowcount or 0
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def _lock_path(thread_id: str) -> str:
    return os.path.join(codex_home(), "thread-writer-locks", f"{thread_id}.lock")


def locked(thread_id: str) -> bool:
    """这条会话此刻有没有别的进程在写（Codex 桌面版 / app-server daemon）。

    注意语义：锁被持有 **不等于** 「那条会话正显示在界面上」——桌面版的
    app-server 会在后台挂着最近用过的会话。所以它只能用来解释「为什么
    投了没人接」，不能拿来当「先切走会话」的硬判据。
    """
    path = _lock_path(thread_id or "")
    if not os.path.exists(path):
        return False
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return False
    try:
        if fcntl is None:
            return False
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def lock_owner(thread_id: str) -> str:
    """锁持有者的进程名，够给用户一句人话就行。查不到就返回空串。"""
    path = _lock_path(thread_id or "")
    if not locked(thread_id):
        return ""
    try:
        pids = subprocess.run(["lsof", "-t", path], capture_output=True,
                              text=True, timeout=5).stdout.split()
    except Exception:
        return ""
    if not pids:
        return ""
    pid = pids[0]
    cmd = ""
    # ps 在受限环境里会被拦，lsof 一般还能用；两条都试，拿到什么算什么。
    for argv in (["ps", "-p", pid, "-o", "command="],
                 ["lsof", "-p", pid, "-Fn", "-a", "-d", "txt"]):
        try:
            cmd = (subprocess.run(argv, capture_output=True, text=True,
                                  timeout=5).stdout or "").strip()
        except Exception:
            continue
        if cmd:
            break
    if not cmd:
        return ""
    if "app-server-daemon" in cmd or "app-server --listen" in cmd:
        return "codex 的后台执行进程（app-server daemon）"
    if "ChatGPT.app" in cmd or "CodexCLI.app" in cmd:
        return "Codex 桌面版"
    return ""


class Tail:
    """盯住一个 rollout 文件，只吐新增的完整行。"""

    def __init__(self, thread_id: str, root: str | None = None):
        self.thread_id = thread_id
        self.root = root
        self.path: str | None = None
        self.pos = 0

    def mark(self) -> str | None:
        """记下当前位置。投递前调用，之后 poll() 只返回这之后写进来的东西。

        返回 None 表示这个 thread 还没有会话文件——投递式通道必须先有一条
        已经存在的会话，否则 codex 那边会直接拒收（no rollout found）。
        """
        self.path = find(self.thread_id, self.root)
        self.pos = os.path.getsize(self.path) if self.path else 0
        return self.path

    def poll(self) -> list:
        if not self.path:
            return []
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return []
        if size < self.pos:          # 文件被换掉/截断了，从头读
            self.pos = 0
        if size == self.pos:
            return []
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read(size - self.pos)
        except OSError:
            return []
        cut = chunk.rfind(b"\n")
        if cut < 0:                  # 只有半行，等下一次
            return []
        self.pos += cut + 1
        out = []
        for line in chunk[:cut].splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line.decode("utf-8", "replace")))
            except ValueError:
                continue             # 坏行跳过，但不能因此卡住整个读取
        return out


class Turn:
    """一轮对话的读端：喂事件，拿「正文 / 是否结束 / 错误」。"""

    def __init__(self):
        self.parts: list[str] = []
        self.started = False
        self.done = False
        self.error = ""      # 只有 task_complete 带出来的错误才算「这一轮失败」
        self.warn = ""       # 中途的 Reconnecting 之类，记一笔但不当失败
        self.turn_id = ""

    # ---------------------------------------------------------------- 正文
    def _append(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        if self.parts and self.parts[-1] == text:
            return                   # 同一条消息被两种事件各报了一遍
        self.parts.append(text)

    @property
    def text(self) -> str:
        return "\n\n".join(self.parts).strip()

    # ---------------------------------------------------------------- 喂事件
    def feed(self, events: list) -> None:
        for ev in events:
            self._one(ev)

    def _one(self, ev: dict) -> None:
        if not isinstance(ev, dict):
            return
        kind = ev.get("type")
        p = ev.get("payload") or {}
        if not isinstance(p, dict):
            p = {}

        if kind == "event_msg":
            t = p.get("type")
            if t == "task_started":
                self.started = True
                self.turn_id = str(p.get("turn_id") or "")
            elif t == "task_complete":
                self.started = True
                self.done = True
                err = p.get("error")
                if err:
                    self.error = (err.get("message") if isinstance(err, dict)
                                  else str(err)) or "codex 报错"
                last = (p.get("last_agent_message") or "").strip()
                if last:
                    # 事件里的最终答复最权威，前面攒的可能只是中间段落
                    self.parts = [last]
            elif t == "item_completed":
                item = p.get("item") or {}
                if isinstance(item, dict) and item.get("type") in (
                    "AgentMessage", "agent_message", "AssistantMessage",
                ):
                    self._append(message_text(item))
        elif kind == "response_item":
            if p.get("type") == "message" and p.get("role") == "assistant":
                self._append(message_text(p))
        elif kind == "error":
            # 中途的「Reconnecting…」也会是这一种，它不代表这一轮失败：
            # 只有 task_complete 里带出来的 error 才算数。
            msg = str(p.get("message") or ev.get("message") or "").strip()
            if msg:
                self.warn = msg[:300]
