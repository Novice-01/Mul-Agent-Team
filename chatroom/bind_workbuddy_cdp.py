#!/usr/bin/env python3
"""命令行入口：把一个成员切到 CDP 通道。

真正的逻辑在 cdp_bind.py（面板按钮走的也是它）。这个文件只是留个能在终端里
跑的壳，方便排查：

    python3 bind_workbuddy_cdp.py                      # WorkBuddy，端口已开，只探测
    python3 bind_workbuddy_cdp.py --agent antigravity
    python3 bind_workbuddy_cdp.py --restart            # 连重启一起做
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cdp_bind as cb  # noqa: E402

CFG_PATH = os.path.join(HERE, "config.json")


def _note(state: str, detail: str) -> None:
    if state == "done":
        print(f"\n{detail}")
    else:
        print(f"  {detail}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="workbuddy", choices=list(cb.AGENTS))
    ap.add_argument("--cdp-url", default=None, help="默认按成员取（WorkBuddy 9223 / Antigravity 9222）")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--wait", type=float, default=180, help="等对话面板出现的秒数")
    ap.add_argument("--restart", action="store_true", help="先退出再带调试端口启动")
    args = ap.parse_args()

    s = cb.spec(args.agent)
    port = args.port or (int(args.cdp_url.rsplit(":", 1)[-1]) if args.cdp_url else s["port"])
    url = args.cdp_url or f"http://127.0.0.1:{port}"

    if not args.restart and not cb.port_open(port):
        print(f"端口 {port} 没开——{s['name']} 不是带调试端口启动的，加 --restart 或去面板点「一键接管」。")
        return 1

    with open(CFG_PATH, encoding="utf-8") as f:
        server_port = int(json.load(f).get("port") or 8090)

    print(f"{s['name']} → CDP（{url}）")
    try:
        out = asyncio.run(cb.takeover(args.agent, port=port, restart=args.restart,
                                      wait=args.wait, cfg_path=CFG_PATH,
                                      server_port=server_port, note=_note))
    except Exception as exc:
        print(f"\n失败：{exc}")
        return 1

    print(f"\n  页面      {out['page']}")
    for k in ("input", "send", "reply"):
        print(f"  {k:9s} {out['draft'][k]}")
    print(f"\n已写入 config.json：drivers.{args.agent} + session_mode.{args.agent} = cdp")
    print("\n完成。回群里发一条消息试试。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
