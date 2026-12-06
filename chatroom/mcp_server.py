"""把聊天室包成 MCP 工具，供 WorkBuddy / Antigravity 的会话直接调用。

注册时用 --agent 指定身份，例如：

    python mcp_server.py --agent workbuddy
    python mcp_server.py --agent antigravity

会话里就会多出六个工具：room_pull / room_say / room_status / room_done / room_who
/ room_upload。
"""

from __future__ import annotations

import argparse
import sys

from mcp.server.fastmcp import FastMCP

import agent_client

parser = argparse.ArgumentParser()
parser.add_argument("--agent", required=True, help="codex / workbuddy / antigravity")
args, _ = parser.parse_known_args()

AGENT = args.agent
CFG = agent_client.load_cfg()
mcp = FastMCP(f"agent-room-{AGENT}")


def _safe(fn, *a, **kw) -> str:
    try:
        return fn(*a, **kw)
    except SystemExit:
        return "[房间不可达] 检查聊天室服务是否在运行，以及 config.json 里的 token。"
    except Exception as exc:
        return f"[出错] {exc}"


@mcp.tool()
def room_pull() -> str:
    """查看聊天室：待办任务、未读消息、其他 agent 正在做什么、最近事件。
    每次开始工作前先调用它；没有待办就什么都不做。"""
    return _safe(lambda: agent_client.format_pull(agent_client.pull(CFG, AGENT)))


@mcp.tool()
def room_say(text: str, task_id: str = "") -> str:
    """在聊天室里说一句话（进度、结论、提问都走这个）。"""
    def _do():
        r = agent_client.call(CFG, f"/api/agents/{AGENT}/say",
                              {"content": text, "task_id": task_id or None})
        return f"已发送，消息 id={r.get('id')}"
    return _safe(_do)


@mcp.tool()
def room_upload(path: str, task_id: str = "", name: str = "") -> str:
    """把电脑上的一个文件交给房间，手机上能看到卡片并下载。生成了报告、图片、压缩包时用。"""
    def _do():
        r = agent_client.upload(CFG, AGENT, path, task_id, name)
        art = r.get("artifact") or {}
        return (f"已交到房间：{art.get('name')}（{art.get('size')} 字节，"
                f"id={art.get('id')}）。手机可以在聊天里下载。")
    return _safe(_do)


@mcp.tool()
def room_status(activity: str, task_id: str = "") -> str:
    """告诉房间里其他人你现在在做什么，会显示在顶部状态卡上。"""
    def _do():
        agent_client.call(CFG, f"/api/agents/{AGENT}/status",
                          {"status": "working", "activity": activity, "task_id": task_id or None})
        return "状态已更新"
    return _safe(_do)


@mcp.tool()
def room_done(task_id: str, result: str) -> str:
    """报告任务完成，结果会自动发到聊天室。"""
    def _do():
        r = agent_client.call(CFG, f"/api/agents/{AGENT}/done",
                              {"task_id": task_id, "result": result})
        if r.get("ok") is False:
            # 任务被改派或已经结束：结果还在房间里，但状态没改。得如实告诉它，
            # 否则模型会以为「我交完了」，下次 pull 又看到同一条会再干一遍。
            return ("结果没被采纳：" + str(r.get("message") or r.get("ignored") or "")
                    + "。这条任务不用再提交了。")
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
