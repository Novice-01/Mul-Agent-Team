"""自动发现：扫描本机的调试端口，认出是哪个应用，并生成驱动配置。

用法：
    python drivers/autodiscover.py            # 只报告
    python drivers/autodiscover.py --write    # 写进 config.json 的 drivers 段

这样你只要「带 --remote-debugging-port 重启应用」，剩下不用手填选择器。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from drivers.cdp import CDPDriver, list_targets  # noqa: E402
from drivers.probe import COLLECT_JS, suggest  # noqa: E402
from drivers import profiles  # noqa: E402

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.environ.get("CHATROOM_CONFIG") or os.path.join(BASE, "config.json")

DEFAULT_PORTS = [9222, 9223, 9224, 9225, 9226]

# 标题里出现这些词，就认成对应的 agent
HINTS = [
    ("antigravity", ["antigravity", "google anti"]),
    ("workbuddy", ["workbuddy", "work buddy"]),
    ("codex", ["codex"]),
]


def guess_agent(title: str, url: str) -> str | None:
    hay = f"{title} {url}".lower()
    for aid, keys in HINTS:
        if any(k in hay for k in keys):
            return aid
    return None


async def inspect(port: int) -> dict | None:
    cdp_url = f"http://127.0.0.1:{port}"
    try:
        targets = list_targets(cdp_url)
    except Exception:
        return None
    pages = [t for t in targets if t.get("type") == "page"]
    if not pages:
        return None

    best = None
    for t in pages:
        driver = CDPDriver({"cdp_url": cdp_url, "match": t.get("url", "")})
        try:
            await driver.connect()
            info = await driver.eval(COLLECT_JS) or {}
        except Exception:
            continue
        finally:
            await driver.close()
        if not info.get("inputs"):
            continue
        draft = suggest(info)
        draft["cdp_url"] = cdp_url
        draft["match"] = (info.get("title") or "")[:20]
        draft["_title"] = info.get("title") or ""
        draft["_agent"] = guess_agent(info.get("title") or "", info.get("url") or "")
        best = draft
        if draft["_agent"]:
            break
    return best


def merge_driver(old: dict, new: dict, force: bool = False) -> tuple[dict, list[str]]:
    """把探测结果并进已有配置：只补空位，不覆盖调好的值。

    整段替换是事故源头——跑一次 --write，手调过的 reply / user_msg 就被
    猜出来的「页面容器」冲掉，之后整页差分把上一轮的答复当成本轮的
    （2026-12-03 的问 A 答 B）。猜出来的东西只在原来的键是空的时候才写，
    除非显式 --force。整页容器连空位都不填：填了比空着更糟。
    """
    out = dict(old or {})
    kept: list[str] = []
    for k, v in new.items():
        if k == "reply" and profiles.is_page_wide(v):
            kept.append(f"{k}（整页容器，忽略）")
            continue
        if force or out.get(k) in (None, "", [], {}):
            out[k] = v
        else:
            kept.append(k)
    return out, kept


async def main_async(write: bool, force: bool = False) -> None:
    found = []
    for port in DEFAULT_PORTS:
        d = await inspect(port)
        if d:
            found.append(d)

    if not found:
        print("没扫到可用的调试端口。")
        print("请先带参数重启目标应用，例如：")
        print("  antigravity.exe --remote-debugging-port=9222")
        print("  \"WorkBuddyAI.exe\" --remote-debugging-port=9223")
        print("注意：要先完全退出旧进程，否则单实例锁会让新进程直接退出。")
        return

    for d in found:
        print(f"\n端口 {d['cdp_url']}  →  {d['_title'] or '(无标题)'}")
        print(f"  识别为   : {d['_agent'] or '未知'}")
        print(f"  输入框   : {d['input']}")
        print(f"  发送按钮 : {d['send']}")
        print(f"  回复区   : {d['reply']}")

    if not write:
        print("\n加 --write 可写进 config.json")
        return

    if not os.path.exists(CFG):
        print(f"\n{CFG} 不存在，先跑 install.bat")
        return

    with open(CFG, encoding="utf-8") as f:
        cfg = json.load(f)

    drivers = cfg.get("drivers") or {}
    modes = cfg.get("session_mode") or {}
    written = []
    for d in found:
        aid = d["_agent"]
        if not aid:
            continue
        clean = {k: v for k, v in d.items() if not k.startswith("_")}
        drivers[aid], kept = merge_driver(drivers.get(aid) or {}, clean, force)
        modes[aid] = "cdp"
        written.append(aid)
        if kept:
            print(f"  {aid}：保留原有 {', '.join(kept)}")

    if not written:
        print("\n扫到了端口，但没认出是哪个 agent（标题里没有关键字）。")
        print("可以手动把上面的选择器填进 config.json。")
        return

    cfg["drivers"] = drivers
    cfg["session_mode"] = modes
    with open(CFG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print(f"\n已写入 config.json，并把 {', '.join(written)} 切换为 cdp 模式。")
    print("重启服务端生效。")


def main() -> None:
    ap = argparse.ArgumentParser(description="扫描调试端口并生成驱动配置")
    ap.add_argument("--write", action="store_true", help="写入 config.json")
    ap.add_argument("--force", action="store_true",
                    help="连已有值一起覆盖（默认只补空位，保住手调的选择器）")
    args = ap.parse_args()
    import asyncio
    asyncio.run(main_async(args.write, args.force))


if __name__ == "__main__":
    main()
