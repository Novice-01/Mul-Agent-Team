#!/usr/bin/env python3
"""把本机某个 Codex 对话绑成群聊成员（命令行版，面板里也能点）。

    python3 bind_session.py              # 列出最近 20 个对话
    python3 bind_session.py 01a22ce5     # 绑这个（id 前缀够唯一就行）
    python3 bind_session.py --clear      # 解绑，房间以后自己开会话

改的是 config.json 里的 sessions.codex。服务在跑的话，面板上点一次
「重新载入」也能生效；命令行这里会顺手 POST 一次 /reload。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(HERE, "config.json")


def load() -> dict:
    with open(CFG_PATH, encoding="utf-8") as f:
        return json.load(f)


def save(cfg: dict) -> None:
    tmp = CFG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, CFG_PATH)


def reload_running(cfg: dict) -> str:
    port = int(cfg.get("port") or 8090)
    token = cfg.get("token") or ""
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/panel/reload",
        method="POST",
        data=b"{}",
        headers={"x-token": token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return "已通知运行中的服务热重载" if r.status == 200 else f"重载返回 {r.status}"
    except Exception as exc:
        return f"服务没在跑或没响应（{exc}），下次启动时自然生效"


def main() -> int:
    import codex_sessions as cs

    rows = cs.list_sessions(20)
    cfg = load()
    cur = ((cfg.get("sessions") or {}).get("codex") or {}).get("id") or ""

    arg = (sys.argv[1] if len(sys.argv) > 1 else "").strip()

    if arg in ("--clear", "-c"):
        sess = dict(cfg.get("sessions") or {})
        sess["codex"] = {"id": "", "label": ""}
        cfg["sessions"] = sess
        save(cfg)
        print("已解绑。房间以后每轮自己新开一条 codex 会话。")
        print(reload_running(cfg))
        return 0

    if not arg:
        print(f"当前绑定：{cur or '（无，房间自己新开会话）'}\n")
        for i, s in enumerate(rows, 1):
            mark = "*" if s["id"] == cur else " "
            folder = (s["cwd"] or "").split("/")[-1] or "-"
            print(f"{mark} {i:2d}. {s['when']}  {folder:14s} {s['title']}")
            print(f"      {s['id']}")
        print("\n用法：python3 bind_session.py <id 前缀>    例：python3 bind_session.py 01a22ce5")
        return 0

    hit = [s for s in rows if s["id"].startswith(arg)]
    if not hit:
        print(f"没找到以 {arg} 开头的会话。跑不带参数的命令看完整列表。")
        return 1
    if len(hit) > 1:
        print(f"{arg} 匹配到 {len(hit)} 个，再补几位：")
        for s in hit:
            print(f"  {s['id']}  {s['title']}")
        return 1

    s = hit[0]
    sess = dict(cfg.get("sessions") or {})
    sess["codex"] = {"id": s["id"], "label": s["title"][:16]}
    cfg["sessions"] = sess
    save(cfg)

    print(f"已绑定：{s['id']}")
    print(f"  标题：{s['title']}")
    print(f"  目录：{s['cwd']}")
    wd = cfg.get("workdir") or ""
    if wd and s["cwd"] and os.path.realpath(wd) != os.path.realpath(s["cwd"]):
        print(f"  注意：房间的工作目录是 {wd}，和这个对话原来的目录不同。")
        print("        续会话时新产生的文件会落在房间目录里。")
    print(reload_running(cfg))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
