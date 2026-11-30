#!/usr/bin/env python3
"""把 WorkBuddy 这条通道从「协作式（等它自己来取）」换成「CDP（服务端直接操作界面）」。

协作式做不到秒级：MCP 工具没人调用就不动，任务只能躺到 15 分钟被改派。
CDP 则是服务端像人一样往输入框里打字、点发送、读回复区，跟 Antigravity 一样。

前提：WorkBuddy 必须带 --remote-debugging-port 启动（Electron 的启动参数，
运行中改不了，只能重启）。重启那步交给 enable_workbuddy_cdp.command。

这个脚本负责：等端口 → 等你在 WorkBuddy 里打开一个对话 → 探选择器 →
写 config.json → 热重载服务。

    python3 bind_workbuddy_cdp.py --cdp-url http://127.0.0.1:9223
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from drivers.cdp import CDPDriver, list_targets  # noqa: E402
from drivers.probe import COLLECT_JS, suggest  # noqa: E402

CFG_PATH = os.path.join(HERE, "config.json")


def _pick_page(entries: list) -> tuple[dict | None, dict | None]:
    """挑「真有对话输入框」的那个页面。

    不能用标题匹配：WorkBuddy 的页面是 buddy-app:// 自定义 scheme，
    标题还经常是空的。直接看哪个页面有可输入的框最靠谱。

    entries 是 [(target, info), ...]——不能拿 target 当 dict 的 key，
    target 是 dict 不可哈希。
    """
    best_t, best_i = None, None
    for t, info in entries:
        if not info or not info.get("inputs"):
            continue
        if best_i is None or len(info["inputs"]) >= len(best_i["inputs"]):
            best_t, best_i = t, info
    return best_t, best_i


async def scan_once(cdp_url: str) -> tuple[dict | None, dict | None]:
    targets = list_targets(cdp_url)
    pages = [t for t in targets if t.get("type") == "page"]
    entries: list = []
    for t in pages:
        d = CDPDriver({"cdp_url": cdp_url, "match": t.get("url", "")})
        try:
            await d.connect()
            info = await d.eval(COLLECT_JS) or {}
        except Exception:
            continue
        finally:
            await d.close()
        entries.append((t, info))
    best_t, best_i = _pick_page(entries)
    if best_t is None:
        # 返回页面清单，方便判断是「没开对话」还是「连错窗口」
        titles = [f"{t.get('title') or '(无标题)'} {t.get('url', '')[:60]}" for t in pages]
        return None, {"pages": titles}
    return best_t, best_i


async def wait_for_panel(cdp_url: str, timeout: float) -> tuple[dict | None, dict | None]:
    end = time.time() + timeout
    last_note = 0.0
    while time.time() < end:
        try:
            t, info = await scan_once(cdp_url)
        except Exception as exc:
            print(f"  连不上调试端口：{exc}")
            t, info = None, None
        if t is not None:
            return t, info
        now = time.time()
        if now - last_note > 10:
            last_note = now
            if info and info.get("pages"):
                print(f"  看到 {len(info['pages'])} 个页面，但都没有对话输入框：")
                for p in info["pages"][:4]:
                    print(f"    - {p}")
            print("  请在 WorkBuddy 里打开一个对话（随便点开一个聊天），脚本会自己继续…")
        await asyncio.sleep(4)
    return None, None


def write_config(draft: dict, path: str | None = None) -> str:
    """把 drivers.workbuddy 和 session_mode 写进去，返回 token（重载要用）。

    path 由调用方指定：面板那边用的是服务进程自己的 cfg_path，
    可能和这里的默认值不同（CHATROOM_CONFIG 之类）。
    """
    cfg_path = path or CFG_PATH
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)

    drivers = dict(cfg.get("drivers") or {})
    wb = dict(drivers.get("workbuddy") or {})
    wb.update(draft)
    drivers["workbuddy"] = wb
    cfg["drivers"] = drivers

    modes = dict(cfg.get("session_mode") or {})
    modes["workbuddy"] = "cdp"
    cfg["session_mode"] = modes

    tmp = cfg_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, cfg_path)
    return cfg.get("token") or ""


def reload_running(cfg_token: str, port: int) -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/panel/reload",
        method="POST", data=b"{}",
        headers={"x-token": cfg_token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            return "服务已热重载" if r.status == 200 else f"重载返回 {r.status}"
    except Exception as exc:
        return f"重载失败（{exc}），重启服务后生效"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cdp-url", default="http://127.0.0.1:9223")
    ap.add_argument("--wait", type=float, default=180, help="等对话面板出现的秒数")
    args = ap.parse_args()

    try:
        list_targets(args.cdp_url)
    except Exception as exc:
        print(f"连不上 {args.cdp_url}：{exc}")
        print("先跑 enable_workbuddy_cdp.command 重启 WorkBuddy，让它带调试端口。")
        return 1

    print(f"调试端口 {args.cdp_url} 已就绪，等服务端能摸到对话输入框…")
    target, info = asyncio.run(wait_for_panel(args.cdp_url, args.wait))
    if target is None:
        print("\n超时：一直没找到对话输入框。")
        print("WorkBuddy 里打开一个聊天窗口后再跑一次这个脚本即可。")
        return 1

    draft = suggest(info)
    draft["cdp_url"] = args.cdp_url.rstrip("/")
    # match 只在同端口有多个页面时用来挑目标；WorkBuddy 一般只有一个对话页，
    # 留空反而更稳（避免标题一变就匹配不上）。
    draft["match"] = ""
    draft["timeout"] = 300

    print("\n探到的选择器：")
    print(f"  页面      {target.get('title') or '(无标题)'}  {target.get('url', '')[:70]}")
    for k in ("input", "send", "reply"):
        print(f"  {k:9s} {draft[k]}")

    if draft["reply"] == "body":
        print("  注意：没识别出消息区，reply 退回 body（整页差分）。能跑但可能读到多余文字。")

    token = write_config(draft)
    print("\n已写入 config.json：drivers.workbuddy + session_mode.workbuddy = cdp")

    with open(CFG_PATH, encoding="utf-8") as f:
        port = int(json.load(f).get("port") or 8090)
    print(reload_running(token, port))
    print("\n完成。回群里发一条消息试试，WorkBuddy 应该秒回。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
