"""扫本机的 Codex 会话，好把某一个「变成群聊成员」。

为什么需要它：面板上的会话绑定要填 thread id，但没人记得住
`01a1b5ec-cd1d-7191-b8e0-dd3195659c89` 这种串。这里直接读
~/.codex/sessions 下的 rollout 文件，把标题、目录、时间列出来，
选一个就等于把那个对话拉进房间。

只读，不改任何会话文件。
"""

from __future__ import annotations

import glob
import json
import os
import sqlite3
import time

ROOT = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def _state_names() -> dict[str, dict]:
    """桌面版给会话起的名字在 state_5.sqlite 的 threads.name 里，rollout 里没有。

    为什么要它：同一个会话在 rollout 里只能看到「第一条用户消息」（比如
    「开始做吧」），而侧栏显示的是 name（「持气率预测 (3)」）。面板只读 rollout
    就会出现「下拉里这一条和我桌面版里看到的那条好像不是一回事」的错觉——
    其实是同一条，只是两个名字。

    immutable=1：只读打开，不跟桌面版抢写锁，也不会触发 -wal 回放。
    """
    db = os.path.join(ROOT, "state_5.sqlite")
    if not os.path.exists(db):
        return {}
    try:
        con = sqlite3.connect(f"file:{db}?immutable=1", uri=True, timeout=1.0)
        try:
            rows = con.execute(
                "select id, name, title, cwd from threads").fetchall()
        finally:
            con.close()
    except Exception:
        return {}                              # 库结构变了就当没有，退回 rollout 标题
    out: dict[str, dict] = {}
    for sid, name, title, cwd in rows:
        out[str(sid)] = {"name": str(name or ""), "title": str(title or ""),
                         "cwd": str(cwd or "")}
    return out

# 值不值得当标题：这些是客户端自动塞进去的环境信息，不是用户说的话
_NOISE = ("<environment_context>", "<user_instructions>", "# AGENTS.md", "<skills_instructions>")


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for c in content:
            if isinstance(c, dict):
                out.append(str(c.get("text") or ""))
        return "\n".join(out)
    return ""


def _scan_one(path: str) -> dict | None:
    """读一个 rollout 文件的开头，凑出 会话 id / 标题 / 工作目录。

    文件可能有几万行（fork 出来的长会话），找到想要的就 break，
    不要整个读进来。
    """
    sid = cwd = originator = ""
    title = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for _ in range(4000):                     # 标题基本都在开头
                line = f.readline()
                if not line:
                    break
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                t = d.get("type")
                p = d.get("payload") or {}
                if t == "session_meta":
                    sid = str(p.get("session_id") or p.get("id") or "")
                    cwd = str(p.get("cwd") or "")
                    originator = str(p.get("originator") or p.get("source") or "")
                    continue
                if not title and t == "response_item" and p.get("type") == "message" \
                        and p.get("role") == "user":
                    txt = _text_of(p.get("content")).strip()
                    if txt and not txt.startswith(_NOISE):
                        title = " ".join(txt.split())[:80]
                if sid and title and cwd:
                    break
    except OSError:
        return None

    if not sid:
        # 文件名兜底：rollout-<时间>-<uuid>[_<分支uuid>].jsonl
        base = os.path.basename(path)[len("rollout-"):-len(".jsonl")]
        parts = base.split("-")
        # 前 6 段是日期时间，后面 5 段是 uuid
        if len(parts) >= 11:
            sid = "-".join(parts[6:11])
    if not sid:
        return None

    try:
        mt = os.path.getmtime(path)
    except OSError:
        mt = 0
    return {
        "id": sid,
        "title": title or "(无标题)",
        "cwd": cwd,
        "source": originator,
        "mtime": mt,
        "when": time.strftime("%m-%d %H:%M", time.localtime(mt)) if mt else "",
    }


def list_sessions(limit: int = 20) -> list[dict]:
    """最近的会话在前。同一个 id 只留一条（fork 会生成多份文件）。"""
    files = glob.glob(os.path.join(ROOT, "sessions", "*", "*", "*", "*.jsonl"))
    files += glob.glob(os.path.join(ROOT, "archived_sessions", "**", "*.jsonl"), recursive=True)
    files.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)

    seen: dict[str, dict] = {}
    for path in files[: max(limit * 4, 60)]:
        info = _scan_one(path)
        if not info:
            continue
        old = seen.get(info["id"])
        if old is None or info["mtime"] > old["mtime"]:
            seen[info["id"]] = info
        if len(seen) >= limit:
            break

    names = _state_names()
    for info in seen.values():
        st = names.get(info["id"]) or {}
        # first 留着：桌面版没起名字时它就是唯一的标题；起了名字也还有参考价值
        info["first"] = info["title"]
        if st.get("name"):
            info["title"] = st["name"]
        info["name"] = st.get("name") or ""
        if not info.get("cwd"):
            info["cwd"] = st.get("cwd") or ""

    out = sorted(seen.values(), key=lambda d: d["mtime"], reverse=True)
    return out[:limit]


def lookup(sid: str) -> dict:
    """单条会话的名字/首句，给「换目标时重算显示名」用。查不到就回空。"""
    sid = str(sid or "").strip()
    if not sid:
        return {}
    st = _state_names().get(sid) or {}
    return {"id": sid, "name": st.get("name") or "", "title": st.get("title") or "",
            "cwd": st.get("cwd") or ""}
