"""给 WorkBuddy / Antigravity 用的命令行客户端。

它们没有入站接口，只能自己来取。用法：

    python agent_client.py --agent workbuddy pull
    python agent_client.py --agent workbuddy status "正在跑测试"
    python agent_client.py --agent workbuddy say "结论是……"
    python agent_client.py --agent workbuddy done --task 20261130-101010-ab12 "结果"

pull 的输出是给人/模型直接读的纯文本：待办任务 + 未读消息 + 其他 agent 在干什么。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.environ.get("CHATROOM_CONFIG") or os.path.join(BASE, "config.json")


def load_cfg() -> dict:
    cfg = {"base_url": "http://127.0.0.1:8090", "token": ""}
    if os.path.exists(CFG_PATH):
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["base_url"] = os.environ.get("ROOM_URL") or cfg.get("base_url") or f"http://127.0.0.1:{cfg.get('port', 8090)}"
    cfg["token"] = os.environ.get("ROOM_TOKEN") or cfg.get("token") or ""
    return cfg


def call(cfg: dict, path: str, payload: dict | None = None) -> dict:
    url = cfg["base_url"].rstrip("/") + path
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method="POST" if data is not None else "GET",
        headers={"Content-Type": "application/json", "x-token": cfg["token"]},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"[HTTP {exc.code}] {body}", file=sys.stderr)
        raise SystemExit(1)
    except urllib.error.URLError as exc:
        print(f"[连不上] {cfg['base_url']} —— {exc.reason}", file=sys.stderr)
        raise SystemExit(2)


def pull(cfg: dict, agent: str, session: str = "") -> dict:
    return call(cfg, f"/api/agents/{agent}/pull", {"session": session})


def format_pull(d: dict) -> str:
    # busy 不是「没活」，是「这个身份现在被另一个会话占着」。
    # 这两件事必须说清楚：模型看到「(无)」会以为今天没事，看到 busy 才知道
    # 该停下——继续干就会变成两个会话同时干活，正是要修的那个毛病。
    if d.get("busy"):
        h = d.get("holder") or {}
        who = h.get("session") or "(未知会话)"
        act = h.get("activity") or ""
        return ("== 本会话现在不接活 ==\n"
                f"{d.get('agent')} 这个身份正被另一个会话占用：{who}"
                + (f"（在忙：{act}）" if act else "")
                + "\n不要领任务、不要交结果（交也会被拒）。\n"
                + str(d.get("hint") or ""))
    lines = []
    tasks = d.get("tasks") or []
    lines.append(f"== 待办任务（{len(tasks)}）==")
    if tasks:
        for t in tasks:
            lines.append(f"[{t['id']}] {t['prompt']}")
            # 凭据要跟着任务一起给出来：交结果（say / done）时得原样带回，
            # 服务端靠它认「这条任务现在归不归你」。不带就等于没凭据，交不上去。
            if t.get("claim"):
                lines.append(f"    claim={t['claim']}（提交结果时带上：room_done task_id=… claim=…）")
    else:
        lines.append("(无)")

    msgs = d.get("messages") or []
    lines.append(f"\n== 新消息（{len(msgs)}）==")
    if msgs:
        for m in msgs:
            who = "我" if m["sender"] == "me" else m["sender"]
            body = m["content"] or ""
            # 命令行里一条几万字会把终端刷没，所以这里只给开头——但必须说清楚
            # 「被截了、原文多长、去哪看全文」。无声截断是最坏的一种：看的人
            # 以为它就说这么多，可能整段结论都漏了。
            if len(body) > 500:
                body = (body[:500]
                        + f"\n  …（还有 {len(m['content']) - 500} 字，共 {len(m['content'])} 字；"
                          f"这条的全文用 --json 看，或到网页/手机上展开）")
            lines.append(f"[{who}] {body}")
    else:
        lines.append("(无)")

    lines.append("\n== 其他成员 ==")
    for p in d.get("peers") or []:
        act = p.get("activity") or ""
        lines.append(f"{p['name']}: {p['status']} {act}".rstrip())

    evs = d.get("events") or []
    if evs:
        lines.append("\n== 最近事件 ==")
        for e in evs[-8:]:
            who = e.get("agent_id") or "系统"
            lines.append(f"{who} · {e['type']} · {(e.get('task_id') or '')[:18]}")
    return "\n".join(lines)


def upload(cfg: dict, agent: str, path: str, task_id: str = "",
           name: str = "") -> dict:
    """把一个文件交给房间。手机上看到的是产物卡片，点一下才下载。"""
    full = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(full):
        raise FileNotFoundError(full)
    with open(full, "rb") as f:
        data = f.read()
    return call(cfg, "/api/artifacts", {
        "name": name or os.path.basename(full),
        "content": base64.b64encode(data).decode("ascii"),
        "agent": agent,
        "task_id": task_id or None,
    })


def cmd_pull(cfg: dict, agent: str, as_json: bool, session: str = "") -> None:
    d = pull(cfg, agent, session)
    print(json.dumps(d, ensure_ascii=False, indent=2) if as_json else format_pull(d))


def main() -> None:
    # --task 两处都能写：放在子命令前后都行。
    # 子命令那份用 SUPPRESS，否则子解析器的默认 None 会把前面已经解析到的
    # 值盖掉（argparse 的子命令会把默认值一并写回主 namespace）。
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--task", default=argparse.SUPPRESS, help="关联的任务 id")
    common.add_argument("--claim", default=argparse.SUPPRESS,
                        help="room_pull 发的一次性凭据；交结果必须带")
    common.add_argument("--session", default=argparse.SUPPRESS,
                        help="会话标识；默认取环境变量 ROOM_SESSION")

    ap = argparse.ArgumentParser(description="Agent Room 客户端")
    ap.add_argument("--agent", required=True, help="codex / workbuddy / antigravity")
    ap.add_argument("--task", default=None, help="关联的任务 id")
    ap.add_argument("--claim", default=None, help="任务凭据（room_pull 给的）")
    ap.add_argument("--session", default=None, help="会话标识，默认 ROOM_SESSION")
    ap.add_argument("--json", action="store_true", help="输出原始 JSON")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("pull", parents=[common], help="取未读消息和待办任务")
    p_say = sub.add_parser("say", parents=[common], help="在房间里说一句")
    p_say.add_argument("text")
    p_status = sub.add_parser("status", parents=[common], help="更新当前在做什么")
    p_status.add_argument("text")
    p_done = sub.add_parser("done", parents=[common], help="报告任务完成")
    p_done.add_argument("result")
    p_up = sub.add_parser("upload", parents=[common], help="把一个文件交到房间")
    p_up.add_argument("path")
    p_up.add_argument("--name", default="", help="展示用的文件名，默认取原文件名")
    sub.add_parser("release", parents=[common],
                   help="让出这个身份（另一个会话可以立刻接手）")

    args = ap.parse_args()
    cfg = load_cfg()
    session = args.session or os.environ.get("ROOM_SESSION") or ""

    if args.cmd == "pull":
        cmd_pull(cfg, args.agent, args.json, session)
    elif args.cmd == "say":
        print(json.dumps(call(cfg, f"/api/agents/{args.agent}/say",
                              {"content": args.text, "task_id": args.task,
                               "claim": args.claim, "session": session}), ensure_ascii=False))
    elif args.cmd == "status":
        print(json.dumps(call(cfg, f"/api/agents/{args.agent}/status",
                              {"status": "working", "activity": args.text, "task_id": args.task,
                               "claim": args.claim, "session": session}),
                         ensure_ascii=False))
    elif args.cmd == "upload":
        r = upload(cfg, args.agent, args.path, args.task or "", args.name)
        art = r.get("artifact") or {}
        print(json.dumps(r, ensure_ascii=False))
        print(f"[已交到房间] {art.get('name')} · {art.get('id')}", file=sys.stderr)
    elif args.cmd == "done":
        r = call(cfg, f"/api/agents/{args.agent}/done",
                 {"result": args.result, "task_id": args.task,
                  "claim": args.claim, "session": session})
        print(json.dumps(r, ensure_ascii=False))
        # ok=false 不是错误，是「这条任务已经不归你了」——退出码保持 0，
        # 但要在 stderr 说清楚，脚本/模型才不会以为交成功了。
        if r.get("ok") is False:
            print(f"[没采纳] {r.get('message') or r.get('ignored')}", file=sys.stderr)
    elif args.cmd == "release":
        r = call(cfg, f"/api/agents/{args.agent}/release", {"session": session})
        print(json.dumps(r, ensure_ascii=False))
        if not r.get("released"):
            print("[没让出] 这个身份现在不是你在占着（租约已经过期，或者本来就归别人）",
                  file=sys.stderr)


if __name__ == "__main__":
    main()
