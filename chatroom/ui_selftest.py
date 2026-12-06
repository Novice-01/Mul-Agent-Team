"""界面自测：在真浏览器里跑真正的页面脚本，验证「执行中」的显示时机。

为什么不用 jsdom：这东西的意义就在于「真浏览器里的 CSS + 真事件循环」。
用 DOM 桩去测，测的是我自己写的桩，不是页面。

为什么不用真 agent：这里要验的是「消息在跑、但还没有新内容」这一个状态，
它完全可以由页面自己的函数造出来（makeMsg / chunk / final 都是全局函数）。
起一个会慢慢说话的假 agent 只会让这个测试变慢、变不稳。

运行：
    python ui_selftest.py
需要本机有 Chrome/Chromium（或设 CHROME 环境变量）。
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import websockets

from drivers import find_chrome  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.join(BASE_DIR, "client")
HTTP_PORT = 18093
CDP_PORT = 9246        # 别用 9222/9223：那是真的浏览器/CDP 端口
CHROME = find_chrome()


class Handler(SimpleHTTPRequestHandler):
    """静态目录 + 一个假的 /api/state。

    真有这个接口，页面 boot() 才会正常走完；不然它会在控制台上反复重连，
    虽然不影响 DOM，但会把「是不是页面自己出错了」搞混。
    """

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/state"):
            body = json.dumps({"messages": [], "agents": []}).encode()
        elif self.path.startswith("/api/messages"):
            # 翻更早用的假数据：5 条 id 更小的消息，没有更多了
            now = time.time()
            rows = [{
                "id": 1000 + i, "ts": now - 1000 + i, "sender": "codex",
                "kind": "agent", "content": f"更早的第 {i} 条\n" * 20,
                "fmt": "plain", "meta": {},
            } for i in range(5)]
            body = json.dumps({"messages": rows, "has_more": False,
                               "oldest": rows[0]["id"]}).encode()
        else:
            super().do_GET()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # 别把访问日志刷到自测输出里
        pass


def serve() -> ThreadingHTTPServer:
    handler = functools.partial(Handler, directory=CLIENT)
    httpd = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def launch_chrome(user_dir: str) -> subprocess.Popen:
    return subprocess.Popen([
        CHROME,
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={user_dir}",
        f"http://127.0.0.1:{HTTP_PORT}/index.html",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_target(seconds: int = 20) -> str:
    """等页面出现，返回它的 webSocketDebuggerUrl。

    只判断「端口通了」不够：端口可能被别的浏览器占着，那样测的就不是本页。
    """
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json", timeout=1) as r:
                targets = json.loads(r.read().decode("utf-8"))
            for t in targets:
                if t.get("type") == "page" and "index.html" in (t.get("url") or ""):
                    return t["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit("页面没起来：检查 Chrome 是否能启动、端口是否被占")


class Page:
    """够用就好的 CDP 客户端：只需要 evaluate。"""

    def __init__(self, ws) -> None:
        self.ws = ws
        self._id = 0

    async def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        mid = self._id
        await self.ws.send(json.dumps({
            "id": mid, "method": method, "params": params or {},
        }))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") != mid:
                continue
            if "error" in msg:
                raise RuntimeError(f"CDP {method}: {msg['error']}")
            return msg.get("result", {})

    async def eval(self, js: str):
        res = await self.call("Runtime.evaluate", {
            "expression": js, "returnByValue": True, "awaitPromise": True,
        })
        if res.get("exceptionDetails"):
            raise RuntimeError(res["exceptionDetails"].get("text") or "JS 抛异常")
        return res.get("result", {}).get("value")

    async def sleep(self, ms: int) -> None:
        await self.eval(f"new Promise(r => setTimeout(r, {ms}))")

    async def ready(self, seconds: float = 20) -> None:
        """等页面真正加载完。

        刚连上 CDP 时页面可能正在从 about:blank 导航到目标地址，
        这时候求值会报「Execution context was destroyed」——必须重试，
        而且重试的等待要放在 Python 侧（JS 侧的执行环境刚被销毁了）。
        """
        end = time.time() + seconds
        while time.time() < end:
            try:
                if await self.eval(
                    "document.readyState === 'complete' && typeof makeMsg === 'function'"
                ):
                    return
            except Exception:
                pass        # 上下文重建中，等下一轮
            await asyncio.sleep(0.2)
        raise SystemExit("页面脚本没加载出来")


# 造一条「正在跑、还没有正文」的消息，和服务端 add_message(meta={"stream": True}) 同形
MAKE = """
makeMsg({id: 99001, ts: Date.now()/1000, sender: 'codex', kind: 'agent',
         content: '', fmt: 'plain', meta: {stream: true}});
!!document.querySelector('.msg .bubble .think')
"""

COUNT_THINK = "document.querySelectorAll('.think').length"
COUNT_LINE = "document.querySelectorAll('.thinkline').length"
BUBBLE_TEXT = "(document.querySelector('.msg .bubble') || {}).textContent || ''"


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        raise AssertionError(f"{name}: 期望 {want!r}，实际 {got!r}")


async def run() -> None:
    ws_url = wait_target()
    async with websockets.connect(ws_url, max_size=8 * 1024 * 1024) as ws:
        page = Page(ws)
        # 页面脚本是否就绪（makeMsg 是全局函数，直接调）
        await page.ready()

        # 1. 消息刚建：一个字都没有，应该立刻是执行中状态（不用等 1.5 秒）
        check("新建的消息立刻显示执行中", await page.eval(MAKE), True)
        check("气泡里只有动画，没有空盒子 + 灰字", await page.eval(COUNT_LINE), 0)

        # 2. 来了一行：动画必须让位给正文
        await page.eval("chunk(99001, '$ npm test\\n')")
        check("收到内容后执行中状态立刻收起", await page.eval(COUNT_THINK), 0)
        check("内容真的写进了气泡", (await page.eval(BUBBLE_TEXT)).strip(), "$ npm test")

        # 3. 之后沉默：1.5 秒后应该重新亮起来（命令在跑、模型在想）
        await page.sleep(1700)
        check("沉默超过 1.5 秒后重新显示", await page.eval(COUNT_THINK), 1)
        check("这时挂在气泡外面，不搅正文", await page.eval(COUNT_LINE), 1)

        await page.eval("chunk(99001, '正在跑…\\n')")
        check("又来内容，气泡下的提示收起", await page.eval(COUNT_LINE), 0)

        # 4. 收尾：说完了就不该再有执行中状态，而且不该被 1.5 秒后重新点亮
        await page.eval("final(99001, '## 结果\\n\\n好了', 'markdown', [])")
        check("final 之后没有执行中状态", await page.eval(COUNT_THINK), 0)
        await page.sleep(1700)
        check("final 之后不会再冒出来", await page.eval(COUNT_THINK), 0)
        check("markdown 真的渲染了", await page.eval(
            "!!document.querySelector('.msg .bubble.md h2')"), True)

        # 5. 超长消息：默认折叠只是视觉裁切，内容必须一个字不少。
        #    这里必须验 textContent 的长度，而不是只看有没有「展开」按钮——
        #    按钮配上被截掉的正文，是最容易骗过人的一种坏实现。
        state = await page.eval("""
        (() => {
          const line = '第 ' + 'x'.repeat(80) + '\\n';
          const text = line.repeat(40);          // 字数和行数都过阈值
          makeMsg({id: 99002, ts: Date.now()/1000, sender: 'codex', kind: 'agent',
                   content: text, fmt: 'plain', meta: {}});
          const el = nodes.get(99002);
          const bub = el.querySelector('.bubble');
          const btn = [...el.querySelectorAll('.acts button')]
                        .find(b => b.textContent.startsWith('展开全文'));
          window.__foldBtn = btn;
          return {
            folded: bub.classList.contains('fold'),
            chars: bub.textContent.length,
            want: text.length,
            height: Math.round(bub.getBoundingClientRect().height),
            hasBtn: !!btn,
          };
        })()
        """)
        check("长消息默认折叠", state["folded"], True)
        check("折叠时全文仍在 DOM 里", state["chars"], state["want"])
        check("折叠时出现了展开按钮", state["hasBtn"], True)
        check("折叠高度被裁到 540px", state["height"], 540)

        await page.eval("window.__foldBtn.click()")
        opened = await page.eval("""
        (() => {
          const bub = nodes.get(99002).querySelector('.bubble');
          return {
            folded: bub.classList.contains('fold'),
            height: Math.round(bub.getBoundingClientRect().height),
            label: window.__foldBtn.textContent,
            chars: bub.textContent.length,
          };
        })()
        """)
        check("展开后不再裁高度", opened["folded"], False)
        check("展开后真的是全文", opened["height"] > 540, True)
        check("展开后按钮变成收起", opened["label"], "收起")
        check("展开没换掉正文", opened["chars"], state["want"])

        # 5b. 过了字数阈值、但根本没被裁：不该出现「展开全文」。
        #     1225 字的正文只藏 25 字，点开肉眼看不到变化，用户会以为按钮坏了。
        #     这里用窄字符（ASCII）铺满字数而不铺满高度，正好复现那个形态。
        thin = await page.eval("""
        (async () => {
          const text = 'room context was injected before every dispatch. '.repeat(30);
          makeMsg({id: 99005, ts: Date.now()/1000, sender: 'codex', kind: 'agent',
                   content: text, fmt: 'plain', meta: {}});
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          const el = nodes.get(99005);
          const bub = el.querySelector('.bubble');
          const btn = [...el.querySelectorAll('.acts button')]
                        .find(b => b.textContent.startsWith('展开全文'));
          return {
            len: text.length,
            height: Math.round(bub.getBoundingClientRect().height),
            hasBtn: !!btn,
            shown: !!btn && getComputedStyle(btn).display !== 'none',
          };
        })()
        """)
        check("字数过阈值但没超一屏", thin["len"] > 1200 and thin["height"] < 540, True)
        check("没被裁就不显示展开按钮", thin["shown"], False)

        # 6. 加载更早：历史插在视点上方，不能把人带回底部。
        await page.eval("""
        (() => {
          const seed = [2001, 2002, 2003].map(id => ({
            id: id, ts: Date.now()/1000, sender: 'codex', kind: 'agent',
            content: ('种子消息 ' + id + '\\n').repeat(40), fmt: 'plain', meta: {} }));
          seed.forEach(m => makeMsg(m));
          oldestId = 2001; hasOlder = true; olderEl.hidden = false;
          list.scrollTop = 240;
          window.__beforeTop = list.scrollTop;
          window.__beforeCount = list.querySelectorAll('.msg').length;
          return true;
        })()
        """)
        await page.eval("loadEarlier()")
        older = await page.eval("""
        (() => {
          const msgs = [...list.querySelectorAll('.msg')];
          return {
            count: msgs.length,
            before: window.__beforeCount,
            first: msgs[0].querySelector('.bubble').textContent.slice(0, 8),
            top: list.scrollTop,
            beforeTop: window.__beforeTop,
            hidden: olderEl.hidden,
          };
        })()
        """)
        check("历史消息插进来了", older["count"] - older["before"], 5)
        check("最早一条在列表最前", older["first"], "更早的第 0 条")
        check("视点没被带回底部", older["top"] > older["beforeTop"] + 500, True)
        check("没有更多时入口收起", older["hidden"], True)

        # 7. 产物卡片：消息里只有 id，下载链接带 token；二进制不给「预览」
        card = await page.eval("""
        (() => {
          makeMsg({id: 99003, ts: Date.now()/1000, sender: 'codex', kind: 'artifact',
                   content: '报告.txt · 1 KB',
                   meta: {artifact: {id: 'abc123', name: '报告.txt', mime: 'text/plain',
                                     size: 1024, kind: 'upload', agent_id: 'codex'}}});
          const el = nodes.get(99003);
          const card = el.querySelector('.artcard');
          const links = [...card.querySelectorAll('a')];
          const steps = renderSteps([{type: 'command', title: '$ make', detail: 'ok',
            artifact: {id: 's1', name: 'out.txt', size: 20}}]);
          return {
            card: !!card,
            name: card && card.querySelector('.artname').textContent,
            href: links[0] && links[0].getAttribute('href'),
            labels: links.map(a => a.textContent),
            stepLink: !!steps.querySelector('.artlinks a'),
          };
        })()
        """)
        check("产物渲染成卡片", card["card"], True)
        check("卡片显示文件名", card["name"], "报告.txt")
        check("下载地址带 token", "token=" in (card["href"] or ""), True)
        check("纯文本给预览按钮", "预览" in card["labels"], True)
        check("步骤里的产物也有下载入口", card["stepLink"], True)

        pic = await page.eval("""
        (() => {
          makeMsg({id: 99004, ts: Date.now()/1000, sender: 'codex', kind: 'artifact',
                   content: 'shot.png',
                   meta: {artifact: {id: 'img1', name: 'shot.png', mime: 'image/png',
                                     size: 2048, kind: 'upload'}}});
          const card = nodes.get(99004).querySelector('.artcard');
          const im = card.querySelector('.artthumb');
          const links = [...card.querySelectorAll('a')];
          return {
            thumb: !!im,
            src: im && im.getAttribute('src'),
            labels: links.map(a => a.textContent),
          };
        })()
        """)
        check("图片产物显示缩略图", pic["thumb"], True)
        check("缩略图走带 token 的 thumb 接口", "/thumb?token=" in (pic["src"] or ""), True)
        check("图片的预览按钮写「看大图」", "看大图" in pic["labels"], True)

        # 7. 「等你选择」：气泡里只留一个入口，选项放在下方弹层里。
        #    这里必须验「点之前不出现选项、点之后顺序一致、回传的是序号」——
        #    只验「有几个按钮」而不验回传值，选项顺序错了照样过。
        ask = await page.eval("""
        (() => {
          const realFetch = window.fetch;
          window.__ans = null;
          window.fetch = (u, o) => {
            if (String(u).includes('/api/answer')) {
              window.__ans = JSON.parse(o.body);
              return Promise.resolve({ok: true, status: 200});
            }
            return realFetch(u, o);
          };
          makeMsg({id: 99006, ts: Date.now()/1000, sender: 'codex', kind: 'agent',
                   content: '跑哪套？', fmt: 'ask',
                   meta: {options: ['只跑 3 个工况', '全量重跑', '先出图再说']}});
          const bub = nodes.get(99006).querySelector('.bubble');
          const entry = bub.querySelector('.askentry');
          const before = document.getElementById('asksheet').classList.contains('on');
          entry.click();
          const rows = [...document.querySelectorAll('#askOpts .opt')];
          return {
            inline: bub.querySelectorAll('.askopt').length,
            entryText: entry.textContent,
            before: before,
            open: document.getElementById('asksheet').classList.contains('on'),
            labels: rows.map(r => r.textContent),
            hint: document.getElementById('askHd').textContent,
          };
        })()
        """)
        check("选项不再摊在气泡里", ask["inline"], 0)
        check("气泡里只有一个入口，并标了项数", ask["entryText"], "选择（3 项）")
        check("没点之前弹层是关着的", ask["before"], False)
        check("点入口才弹出选项层", ask["open"], True)
        check("弹层里的选项数量和顺序都对", ask["labels"],
              ["只跑 3 个工况", "全量重跑", "先出图再说"])
        check("弹层标题说清是谁在等", "Codex" in ask["hint"], True)

        picked = await page.eval("""
        (() => {
          [...document.querySelectorAll('#askOpts .opt')][1].click();
          const entry = nodes.get(99006).querySelector('.askentry');
          return {
            open: document.getElementById('asksheet').classList.contains('on'),
            ans: window.__ans,
            text: entry.textContent,
            disabled: entry.disabled,
          };
        })()
        """)
        check("选完立刻收起弹层", picked["open"], False)
        check("回传的是序号不是文字", picked["ans"], {"id": 99006, "choice": 1})
        check("入口变成已提交并禁用", (picked["text"], picked["disabled"]),
              ("已提交…", True))


def main() -> None:
    if not CHROME:
        raise SystemExit("没找到 Chrome/Chromium，装一个或设 CHROME 环境变量指向可执行文件")
    httpd = serve()
    user_dir = tempfile.mkdtemp()
    chrome = launch_chrome(user_dir)
    try:
        asyncio.run(run())
    finally:
        chrome.terminate()
        try:
            chrome.wait(timeout=10)
        except Exception:
            chrome.kill()
        httpd.shutdown()
    print("界面自测全部通过")


if __name__ == "__main__":
    main()
