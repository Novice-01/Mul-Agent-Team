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
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
  };
  const rect = (el) => {
    const r = el.getBoundingClientRect();
    return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
  };
  const sel = (el) => {
    const tag = el.tagName.toLowerCase();
    if (el.id && !/^[0-9]/.test(el.id)) return '#' + CSS.escape(el.id);
    const dt = el.getAttribute('data-testid');
    if (dt) return `[data-testid="${dt}"]`;
    // 语义属性比类名可靠（类名是 CSS Modules 生成的，改版就变）
    for (const k of ['data-assistant-content', 'data-markdown-content']) {
      const v = el.getAttribute(k);
      if (v) return `[${k}="${v}"]`;
    }
    const al = el.getAttribute('aria-label');
    if (al) return `${tag}[aria-label="${al}"]`;
    const ph = el.getAttribute('placeholder');
    if (ph) return `${tag}[placeholder="${ph}"]`;
    // 可编辑区优先用属性选，别用类名：类名多是 CSS Modules 的
    // _editable_1cxd2_1 这种哈希，改一版就失效
    if (el.isContentEditable) return `${tag}[contenteditable="true"]`;
    const cls = (el.className || '').toString().trim().split(/\s+/).filter(Boolean);
    const stable = cls.filter(c => !/^_?[A-Za-z]+_[a-z0-9]{5,}_[0-9]+$/.test(c));
    // 只取第一个类名：第二个多半是状态修饰（--virtual-anchored 之类），
    // 状态一变选择器就废。首类名太泛时才多带一个。
    const GENERIC = /^(content|container|wrapper|main|list|item|row|box|inner|outer|root|panel|section|body|area|view|scroll)$/;
    const use = stable.length ? (GENERIC.test(stable[0]) ? stable.slice(0, 2) : stable.slice(0, 1)) : [];
    if (use.length) return tag + '.' + use.join('.');
    if (cls.length) return tag + '.' + cls.slice(0, 1).join('.');
    return tag;
  };
  const pick = (el) => ({
    tag: el.tagName.toLowerCase(),
    selector: sel(el),
    aria: el.getAttribute('aria-label') || '',
    placeholder: el.getAttribute('placeholder') || '',
    editable: !!el.isContentEditable,
    text: (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 40),
    visible: vis(el),
    rect: rect(el),
  });
  const q = (s, n) => [...document.querySelectorAll(s)].filter(vis).slice(0, n).map(pick);

  // 发送键：很多应用不是 <button>，WorkBuddy 就是个带 cr-input-toolbar__send
  // 类名的 div，按「文字/类名/aria 里有 send/发送/提交」来找
  // 只看类名 / aria / title，不看 innerText——整页容器的 innerText 里随便
  // 一句话带「发送」二字就会把自己认成发送键（刚踩过）。
  // 例外：叶子节点上用短文字当标签的按钮。
  const sends = [...document.querySelectorAll('button, [role="button"], div, span, a')]
    .filter(el => {
      if (!vis(el) || el.children.length > 2) return false;
      const hay = ((el.className || '').toString() + ' ' + (el.getAttribute('aria-label') || '')
        + ' ' + (el.getAttribute('title') || '')).toLowerCase();
      if (/send|发送|提交|submit/.test(hay)) return true;
      const t = (el.innerText || '').trim();
      return t.length <= 12 && /^(send|发送|提交|submit)$/i.test(t);
    })
    .slice(0, 10).map(pick);

  // 消息区：优先「真的在滚动」的容器，而且要带子节点——空 div 不算
  // 侧边栏的对话列表也带 conversation/message 字样，必须排掉，
  // 否则「消息区」会被认成左边那一列标题
  const NOISE = /logo|sidebar|conversation-list|conversation-item|conversation-section|conversation-tasks|agent-card|tab|popover|tooltip|menu/;
  // 有语义标记的聊天组件（WorkBuddy 是 data-assistant-content / data-markdown-content）
  // 比按类名猜准得多：读出来只有回复正文，不带时间戳、耗时、模型名这些噪声
  const assistant = [...document.querySelectorAll(
      '[data-assistant-content="true"], [data-markdown-content="true"], [data-role="assistant"], .assistant-message')]
    .filter(vis).slice(0, 6).map(el => ({...pick(el), kids: el.children.length}));

  // 用户自己发的消息，用来确认「这次真的发出去了」：
  // 发送后它不增长，就说明消息被吞了（对话正在生成时就是这样）
  const userMsgs = [...document.querySelectorAll(
      '.cr-self-message, [data-role="user"], .user-message, [class*="self-message"]')]
    .filter(vis).slice(0, 4).map(pick);

  const areas = [...document.querySelectorAll('[role="log"], main, section, div, ul')]
    .filter(el => {
      if (!vis(el)) return false;
      const hay = ((el.className || '').toString() + ' ' + (el.id || '')).toLowerCase();
      if (NOISE.test(hay)) return false;
      return /message|chat|conversation|transcript|log|msg/.test(hay);
    })
    .slice(0, 24)
    .map(el => ({...pick(el), kids: el.children.length,
                 sh: el.scrollHeight, ch: el.clientHeight}));

  return {
    title: document.title,
    url: location.href,
    inputs: q('textarea, input[type="text"], [contenteditable="true"], [role="textbox"]', 12),
    buttons: q('button, [role="button"]', 20),
    sends,
    areas,
    assistant,
    userMsgs,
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


def _near(send: dict, box: list) -> float:
    """发送键离输入框的远近。发送键通常在输入框正下方靠右，所以：

    - 竖直差越小越好
    - 水平只要落在输入框那一列（左右各放 40px 余量）就不罚；
      完全偏到侧边栏去了才按距离重罚
    """
    x, y, w, h = box
    sx, sy, sw, sh = send.get("rect") or [0, 0, 0, 0]
    dy = abs((sy + sh / 2) - (y + h / 2))
    if x - 40 <= sx <= x + w + 40:
        dx = 0
    else:
        dx = min(abs(sx - x), abs(sx - (x + w)))
    return dy + dx * 2


def suggest(page: dict) -> dict:
    """给一份能直接用的配置草案。

    宁可留空也不要瞎猜：
    - send 为空 → 驱动退化成按 Enter 发送，比点错按钮安全得多
    - reply 为空 → 退回 body 整页差分
    """
    inputs = page.get("inputs") or []
    # 可编辑区优先（聊天框现在多半是 contenteditable，选择器也更稳）
    inputs = sorted(inputs, key=lambda e: (not e.get("editable"), e["tag"] != "textarea"))
    inp = inputs[0] if inputs else None

    send = None
    if inp:
        cands = sorted(page.get("sends") or [], key=lambda e: _near(e, inp["rect"]))
        # 只接受离输入框足够近的，别把侧边栏的「运行」当成发送
        if cands and _near(cands[0], inp["rect"]) < 260:
            send = cands[0]

    assistant = [a for a in (page.get("assistant") or []) if a.get("kids")]
    if assistant:
        # 只取回复正文，别退回去读整块消息列表（那里混着时间戳和耗时）
        return {
            "cdp_url": "http://127.0.0.1:9222",
            "match": "",
            "input": inp["selector"] if inp else "<填输入框选择器>",
            "send": send["selector"] if send else "",
            "reply": assistant[0]["selector"],
            "user_msg": (page.get("userMsgs") or [{}])[0].get("selector", ""),
            "settle": 1.5,
            "poll": 0.4,
            "timeout": 180,
        }

    areas = [a for a in (page.get("areas") or []) if a.get("kids")]
    areas.sort(key=lambda a: ((a.get("sh") or 0) - (a.get("ch") or 0)) > 40, reverse=True)
    areas.sort(key=lambda a: (a.get("sh") or 0), reverse=True)

    return {
        "cdp_url": "http://127.0.0.1:9222",
        "match": "",
        "input": inp["selector"] if inp else "<填输入框选择器>",
        "send": send["selector"] if send else "",
        "reply": areas[0]["selector"] if areas else "body",
        "user_msg": (page.get("userMsgs") or [{}])[0].get("selector", ""),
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
