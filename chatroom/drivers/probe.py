"""选择器探测器。

连上某个 Electron 应用的调试端口，把它页面里的输入框、按钮、消息区
全部列出来，并给出可直接粘贴进 config.json 的选择器。

用法：
    python drivers/probe.py --cdp-url http://127.0.0.1:9223
    python drivers/probe.py --cdp-url http://127.0.0.1:9223 --match workbuddy
    python drivers/probe.py --cdp-url http://127.0.0.1:9223 --json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from drivers.cdp import CDPDriver, list_targets  # noqa: E402

COLLECT_JS = r"""
(() => {
  const sel = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const dt = el.getAttribute('data-testid');
    if (dt) return `[data-testid="${dt}"]`;
    const al = el.getAttribute('aria-label');
    if (al) return `${el.tagName.toLowerCase()}[aria-label="${al}"]`;
    const ph = el.getAttribute('placeholder');
    if (ph) return `${el.tagName.toLowerCase()}[placeholder="${ph}"]`;
    const cls = (el.className || '').toString().trim().split(/\s+/).filter(Boolean);
    if (cls.length) return el.tagName.toLowerCase() + '.' + cls.slice(0, 2).join('.');
    return el.tagName.toLowerCase();
  };
  const pick = (el) => ({
    tag: el.tagName.toLowerCase(),
    selector: sel(el),
    aria: el.getAttribute('aria-label') || '',
    placeholder: el.getAttribute('placeholder') || '',
    text: (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 40),
    visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
  });
  const q = (s, n) => [...document.querySelectorAll(s)].filter(e => e.offsetParent !== null).slice(0, n).map(pick);
  return {
    title: document.title,
    url: location.href,
    inputs: q('textarea, input[type="text"], [contenteditable="true"], [role="textbox"]', 12),
    buttons: q('button, [role="button"]', 20),
    areas: q('[role="log"], [data-testid*="message"], [class*="message"], [class*="chat"], [class*="conversation"], [class*="transcript"], [class*="log"], [class*="msg"], [id*="log"], [id*="message"], main', 10),
  };
})()
"""


def render(page: dict, index: int) -> None:
    print(f"\n=== 页面 {index}: {page['title'] or '(无标题)'} ===")
    print(f"    {page['url']}")

    print(f"\n  输入框（{len(page['inputs'])}）")
    if not page["inputs"]:
        print("    (没找到，可能需要先点开对话面板)")
    for e in page["inputs"]:
        extra = e["placeholder"] or e["aria"] or ""
        print(f"    {e['selector']:<52} {extra[:28]}")

    print(f"\n  按钮（{len(page['buttons'])}）")
    for e in page["buttons"][:12]:
        label = e["text"] or e["aria"] or ""
        print(f"    {e['selector']:<52} {label[:28]}")

    print(f"\n  消息 / 对话区（{len(page['areas'])}）")
    for e in page["areas"]:
        print(f"    {e['selector']:<52} {e['text'][:28]}")


def suggest(page: dict) -> dict:
    """给一份能直接用的配置草案。"""
    inputs = [e for e in page["inputs"] if e["tag"] in ("textarea", "div")] or page["inputs"]
    send = None
    for e in page["buttons"]:
        label = (e["text"] + " " + e["aria"]).lower()
        if any(k in label for k in ("send", "发送", "submit", "提交", "run", "运行")):
            send = e
            break
    areas = page["areas"]
    return {
        "cdp_url": "http://127.0.0.1:9222",
        "match": (page["title"] or "")[:20],
        "input": inputs[0]["selector"] if inputs else "<填输入框选择器>",
        "send": send["selector"] if send else "<填发送按钮选择器>",
        "reply": areas[-1]["selector"] if areas else "body",
        "settle": 1.5,
        "poll": 0.4,
        "timeout": 180,
    }


async def main() -> None:
    ap = argparse.ArgumentParser(description="列出 Electron 应用的可操控元素")
    ap.add_argument("--cdp-url", default="http://127.0.0.1:9222")
    ap.add_argument("--match", default="", help="只探测 URL/标题包含该词的页面")
    ap.add_argument("--json", action="store_true", help="输出可粘贴的配置草案")
    args = ap.parse_args()

    try:
        targets = list_targets(args.cdp_url)
    except Exception as exc:
        raise SystemExit(
            f"连不上 {args.cdp_url}：{exc}\n"
            "确认应用是用 --remote-debugging-port 启动的，端口号对得上。"
        )

    pages = [t for t in targets if t.get("type") == "page"]
    if args.match:
        needle = args.match.lower()
        pages = [t for t in pages if needle in f"{t.get('url','')} {t.get('title','')}".lower()] or pages

    if not pages:
        raise SystemExit("没有可探测的页面")

    results = []
    for i, t in enumerate(pages, 1):
        driver = CDPDriver({"cdp_url": args.cdp_url, "match": t.get("url", "")})
        try:
            await driver.connect()
            info = await driver.eval(COLLECT_JS) or {}
            results.append(info)
            if not args.json:
                render(info, i)
        except Exception as exc:
            print(f"页面 {i} 探测失败：{exc}")
        finally:
            await driver.close()

    if args.json and results:
        draft = suggest(results[0])
        print(json.dumps(draft, ensure_ascii=False, indent=2))
        if draft["reply"] == "body":
            print("\n注意：没识别出消息区，reply 先给了 body（整页差分）。", file=sys.stderr)
            print("跑起来若读到多余文字，用 F12 找消息容器再填进去。", file=sys.stderr)
    elif results:
        print("\n提示：加 --json 可以直接输出配置草案。")


if __name__ == "__main__":
    asyncio.run(main())
