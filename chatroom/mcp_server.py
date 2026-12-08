"""把聊天室包成 MCP 工具，供 WorkBuddy / Antigravity 的会话直接调用。

注册时用 --agent 指定身份，例如：

    python mcp_server.py --agent workbuddy
    python mcp_server.py --agent antigravity

会话里就会多出七个工具：room_pull / room_say / room_status / room_done / room_who
/ room_upload / room_release。
"""

from __future__ import annotations

import argparse
import os
import socket
import sys

from mcp.server.fastmcp import FastMCP

import agent_client

parser = argparse.ArgumentParser()
parser.add_argument("--agent", required=True, help="codex / workbuddy / antigravity")
args, _ = parser.parse_known_args()

AGENT = args.agent
CFG = agent_client.load_cfg()
mcp = FastMCP(f"agent-room-{AGENT}")

# 每个 MCP 服务进程 = 一个「会话」。
#
# 这不是装样子：房间以前只按人分派（assignee=workbuddy），同一台机器上开着
# 两个 WorkBuddy 会话时，两边都会去 room_pull，同一条任务谁先拿到谁算，
# 干完再把手上的结论交回来——于是「以后发版要三段齐发」那条任务收到的是
# 另一个会话「解压 project_work」的结果（2026-12-08 真事）。
# 现在领任务时服务端发一次性 claim，交结果必须原样带回，并且记下是哪个会话
# 领的；这个进程内把 claim 缓存住，工具调用方式不变。
SESSION = os.environ.get("ROOM_SESSION") or (
    f"mcp-{socket.gethostname().split('.')[0][:10]}-{os.getpid()}"
)
_CLAIMS: dict[str, str] = {}
_ACTIVE: list = [""]


def _remember(tasks: list) -> None:
    for t in tasks or []:
        if t.get("claim"):
            _CLAIMS[t["id"]] = t["claim"]
    _ACTIVE[0] = (tasks or [{}])[0].get("id") or ""


def _tid_claim(task_id: str = "") -> tuple[str, str]:
    tid = task_id or _ACTIVE[0] or ""
    return tid, _CLAIMS.get(tid, "")


def _safe(fn, *a, **kw) -> str:
    try:
        return fn(*a, **kw)
    except SystemExit:
        return "[房间不可达] 检查聊天室服务是否在运行，以及 config.json 里的 token。"
    except Exception as exc:
        return f"[出错] {exc}"


@mcp.tool()
def room_pull() -> str:
    """查看聊天室：待办任务（带 claim 凭据）、未读消息、其他 agent 在做什么、最近事件。
    每次开始工作前先调用它；没有待办就什么都不做。
    有任务时会拿到 task_id 和 claim——后面 room_say / room_done 会自动带上，
    不用手抄；但如果要显式指定，就原样传。
    如果返回「本会话现在不接活」，说明这个身份正被另一个窗口的会话占着：
    停下来，别领任务也别交结果（交也会被拒），等那边收工再 pull。"""
    def _do():
        d = agent_client.pull(CFG, AGENT, SESSION)
        _remember(d.get("tasks") or [])
        return agent_client.format_pull(d)
    return _safe(_do)


@mcp.tool()
def room_release() -> str:
    """收工让出这个身份：同一台机器上另一个窗口的会话可以立刻接手。
    正常交完 room_done 会自动让出，只有「这个窗口不干了、要换窗口干」时才需要手动调。"""
    def _do():
        r = agent_client.call(CFG, f"/api/agents/{AGENT}/release", {"session": SESSION})
        _CLAIMS.clear()
        _ACTIVE[0] = ""
        if not r.get("released"):
            return "没让出：这个身份现在不归本会话占着（可能已经过期，或本来就属于别的会话）。"
        return "已让出。另一个窗口的会话现在 room_pull 就能接手。"
    return _safe(_do)


@mcp.tool()
def room_say(text: str, task_id: str = "") -> str:
    """在聊天室里说一句话（进度、结论、提问都走这个）。
    手上握着任务时会自动挂到那条任务下面；没任务的纯旁白也能发。"""
    def _do():
        tid, claim = _tid_claim(task_id)
        r = agent_client.call(CFG, f"/api/agents/{AGENT}/say",
                              {"content": text, "task_id": tid or None,
                               "claim": claim, "session": SESSION})
        return f"已发送，消息 id={r.get('id')}"
    return _safe(_do)


@mcp.tool()
def room_upload(path: str, task_id: str = "", name: str = "") -> str:
    """把电脑上的一个文件交给房间，手机上能看到卡片并下载。生成了报告、图片、压缩包时用。"""
    def _do():
        r = agent_client.upload(CFG, AGENT, path, task_id or _ACTIVE[0], name)
        art = r.get("artifact") or {}
        return (f"已交到房间：{art.get('name')}（{art.get('size')} 字节，"
                f"id={art.get('id')}）。手机可以在聊天里下载。")
    return _safe(_do)


@mcp.tool()
def room_status(activity: str, task_id: str = "") -> str:
    """告诉房间里其他人你现在在做什么，会显示在顶部状态卡上。"""
    def _do():
        tid, claim = _tid_claim(task_id)
        agent_client.call(CFG, f"/api/agents/{AGENT}/status",
                          {"status": "working", "activity": activity,
                           "task_id": tid or None, "claim": claim, "session": SESSION})
        return "状态已更新"
    return _safe(_do)


@mcp.tool()
def room_done(task_id: str, result: str) -> str:
    """报告任务完成，结果会自动发到聊天室。
    只交你自己手上那条：凭据对不上服务端会直接拒收（结果不会进房间）。
    如果没有 task_id，就交当前手上那条。"""
    def _do():
        tid, claim = _tid_claim(task_id)
        if not tid:
            return "现在手上没有任务，不需要交结果。要说话用 room_say。"
        r = agent_client.call(CFG, f"/api/agents/{AGENT}/done",
                              {"task_id": tid, "claim": claim, "result": result,
                               "session": SESSION})
        if r.get("ok") is False:
            # 任务被改派或已经结束：结果还在房间里，但状态没改。得如实告诉它，
            # 否则模型会以为「我交完了」，下次 pull 又看到同一条会再干一遍。
            return ("结果没被采纳：" + str(r.get("message") or r.get("ignored") or "")
                    + "。这条任务不用再提交了。")
        _ACTIVE[0] = ""
        return "已提交结果"
    return _safe(_do)


@mcp.tool()
def room_who() -> str:
    """只看其他成员在做什么，不消费未读消息。"""
    def _do():
        # /api/health 是探活口，特意不带成员信息（本机每几秒就要打一次）。
        # 要名单得走 /api/state——那里才有 agents。
        d = agent_client.call(CFG, "/api/state", None)
        lines = []
        for a in d.get("agents", []):
            act = a.get("activity") or ""
            lines.append(f"{a['name']}: {a['status']} {act}".rstrip())
        return "\n".join(lines) or "(空)"
    return _safe(_do)


if __name__ == "__main__":
    print(f"[agent-room] 以 {AGENT} 身份启动 MCP 服务", file=sys.stderr)
    mcp.run()
