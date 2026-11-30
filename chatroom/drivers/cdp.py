"""通过 Chrome DevTools Protocol 操控 Electron / 浏览器页面。

Antigravity 是 VS Code 系（Electron）。带 --remote-debugging-port 启动后，
它会像 Chrome 一样暴露 CDP，于是可以：

  1. 找到它的页面
  2. 把文字写进输入框（触发 React 的 input 事件）
  3. 点发送（或派发 Enter）
  4. 轮询回复区域，把新增文字读出来

这条路比"看屏幕点鼠标"稳得多，因为它不依赖坐标和窗口位置；
但依赖选择器，IDE 改版就可能要跟着改——所以选择器全部写在配置里。
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.request

import websockets


def list_targets(cdp_url: str) -> list:
    with urllib.request.urlopen(cdp_url.rstrip("/") + "/json", timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def pick_target(targets: list, match: str = "") -> dict | None:
    pages = [t for t in targets if t.get("type") == "page"]
    if match:
        needle = match.lower()
        for t in pages:
            hay = f"{t.get('url', '')} {t.get('title', '')}".lower()
            if needle in hay:
                return t
    return pages[0] if pages else None


class CDPDriver:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._id = 0
        self.ws = None
        self._missing = ""      # connect() 记下的「哪个选择器在所有页面都没命中」

    # ---------------------------------------------------------- 连接
    async def connect(self) -> "CDPDriver":
        """连上目标页面。

        没配 match 时不能盲取 pages[0]：一个应用常有好几个 page
        （设置、欢迎页、正在跑的那个对话），打错页面就是「找不到输入框」。
        所以有 input 选择器时，挨个连上去问一句「你这儿有这个元素吗」，
        第一个答「有」的就是它；都没有才退回 pages[0]。
        """
        targets = [t for t in list_targets(self.cfg["cdp_url"]) if t.get("type") == "page"]
        target = pick_target(targets, self.cfg.get("match", ""))
        if not target:
            raise RuntimeError(f"{self.cfg['cdp_url']} 上没有可用页面")

        sel = self.cfg.get("input") or ""
        tried = []
        for cand in targets:
            try:
                ws = await websockets.connect(cand["webSocketDebuggerUrl"],
                                              max_size=32 * 1024 * 1024)
            except Exception:
                continue
            self.ws = ws
            if not sel:
                target = cand
                break
            try:
                if await self.eval(f"!!document.querySelector({json.dumps(sel)})"):
                    target = cand
                    break
            except Exception:
                pass
            tried.append(cand.get("title") or cand.get("url", "")[:40])
            await self.close()

        if not self.ws:
            # 一个都没有：连回默认页，让 ask() 报出具体是哪个选择器没命中
            target = pick_target(targets, self.cfg.get("match", ""))
            self.ws = await websockets.connect(target["webSocketDebuggerUrl"],
                                              max_size=32 * 1024 * 1024)
            if tried:
                self._missing = f"{sel} 在 {len(tried)} 个页面里都没有（试过：{'；'.join(tried[:4])}）"
        self._target = target
        return self

    async def close(self) -> None:
        if self.ws:
            await self.ws.close()
            self.ws = None

    async def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        mid = self._id
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") != mid:
                continue
            if "error" in msg:
                raise RuntimeError(f"CDP {method}: {msg['error']}")
            return msg.get("result", {})

    async def wait_for(self, selector: str, timeout: float = 20) -> bool:
        """页面可能是刚打开的，DOM 还没就绪，先等元素出现。"""
        end = time.time() + timeout
        while time.time() < end:
            try:
                if await self.eval(f"!!document.querySelector({json.dumps(selector)})"):
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.2)
        return False

    async def eval(self, js: str):
        r = await self.call("Runtime.evaluate", {
            "expression": js, "returnByValue": True, "awaitPromise": True,
        })
        return r.get("result", {}).get("value")

    # ---------------------------------------------------------- 操作
    @staticmethod
    def _diff(before: str, cur: str) -> str:
        """取「新长出来的那部分」。

        虚拟列表（WorkBuddy 的 .cr-message-list 就是）在滚动时会把顶部
        旧消息卸载，整段 innerText 的前缀就变了，startswith 直接失效。
        这时退一步取最长公共前缀，剩下的才是新增内容。
        """
        if not before:
            return cur
        if cur.startswith(before):
            return cur[len(before):]
        n, i = min(len(before), len(cur)), 0
        while i < n and before[i] == cur[i]:
            i += 1
        return cur[i:]

    def _read_js(self, sel: str) -> str:
        return f"(()=>{{const e=document.querySelector({json.dumps(sel)});return e?e.innerText:''}})()"

    def _read_input_js(self, sel: str) -> str:
        """读输入框里的内容：textarea/input 用 value，contenteditable 用 innerText。"""
        return f"""(()=>{{const e=document.querySelector({json.dumps(sel)});
  if(!e) return '';
  return (typeof e.value === 'string') ? e.value : (e.innerText || '');}})()"""

    def _click_js(self, sel: str) -> str:
        return f"(()=>{{const b=document.querySelector({json.dumps(sel)});if(!b)return false;b.click();return true}})()"

    # ---------------------------------------------------------- 真实输入
    # 为什么不用 JS 改 DOM：
    #   React/Lexical/ProseMirror 这类编辑器的 DOM 是 model 渲染出来的。
    #   直接 el.textContent = ... 只改了画面，model 仍为空，于是发送键一直
    #   是禁用的——表现就是「字看得见、发不出去、手动点也没反应」（踩过）。
    #   只有让浏览器走原生输入路径，编辑器才会收到可信的 beforeinput/input，
    #   把 model 同步过去。CDP 的 Input 域正是做这件事的。
    async def type_text(self, sel: str, text: str) -> str:
        """聚焦 → 全选 → 用 CDP 真实输入覆盖选区。返回 ok / missing / mismatch。"""
        state = await self.eval(f"""(()=>{{
  const e = document.querySelector({json.dumps(sel)});
  if (!e) return 'missing';
  e.focus();
  if (e.isContentEditable) {{
    const r = document.createRange();
    r.selectNodeContents(e);
    const s = window.getSelection();
    s.removeAllRanges(); s.addRange(r);
  }} else if (typeof e.select === 'function') {{
    e.select();
  }}
  return 'focused';
}})()""")
        if state != "focused":
            return "missing"

        try:
            await self.call("Input.insertText", {"text": text})
        except Exception:
            # 很老的 CDP 没有 insertText，退回逐字符
            for ch in text:
                await self.call("Input.dispatchKeyEvent",
                                {"type": "char", "text": ch, "unmodifiedText": ch})

        got = (await self.eval(self._read_input_js(sel)) or "").strip()
        return "ok" if got == text.strip() else "mismatch"

    async def click_real(self, sel: str) -> bool:
        """用真实鼠标事件点击元素中心。

        JS 的 el.click() 只派发 click，很多组件监听的是 pointerdown/mousedown，
        或者判断 event.isTrusted，于是点了等于没点。
        """
        box = await self.eval(f"""(()=>{{const e=document.querySelector({json.dumps(sel)});
  if(!e) return null; const r=e.getBoundingClientRect();
  if (r.width<=0 || r.height<=0) return null;
  return [r.x + r.width/2, r.y + r.height/2];}})()""")
        if not box:
            return False
        x, y = box
        await self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        for t in ("mousePressed", "mouseReleased"):
            await self.call("Input.dispatchMouseEvent",
                            {"type": t, "x": x, "y": y, "button": "left", "clickCount": 1})
        return True

    async def press_enter(self) -> None:
        """真实回车。keyDown 带 text='\\r' 才会被当成提交/换行，而不是空按键。"""
        await self.call("Input.dispatchKeyEvent", {
            "type": "keyDown", "key": "Enter", "code": "Enter",
            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13, "text": "\r",
        })
        await self.call("Input.dispatchKeyEvent", {
            "type": "keyUp", "key": "Enter", "code": "Enter",
            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
        })

    async def send_disabled(self, sel: str) -> bool:
        """发送键当前是不是禁用的（aria-disabled / disabled / pointer-events）。"""
        return bool(await self.eval(f"""(()=>{{const b=document.querySelector({json.dumps(sel)});
  if(!b) return true;
  if (b.disabled === true) return true;
  if (b.getAttribute('aria-disabled') === 'true') return true;
  if (getComputedStyle(b).pointerEvents === 'none') return true;
  return false;}})()"""))

    async def _check_conversation(self) -> None:
        """确认当前打开的是约定的那个会话，否则宁可不发。"""
        expect = (self.cfg.get("expect_title") or "").strip()
        if not expect:
            return
        sel = (self.cfg.get("title") or "").strip()
        if not sel:
            raise RuntimeError("配置了 expect_title 但没给 title 选择器，无法校验当前会话")
        await self.wait_for(sel, 5)
        cur = (await self.eval(self._read_js(sel)) or "").strip()
        if expect not in cur:
            raise RuntimeError(
                f"当前对话是「{cur[:30] or '(空)'}」，不是约定的「{expect}」——已中止，避免打错会话"
            )

    async def ask(self, text: str, on_chunk=None) -> str:
        if not self.ws:
            await self.connect()

        sel_in = self.cfg["input"]
        sel_send = self.cfg.get("send", "")
        sel_reply = self.cfg.get("reply") or "body"

        await self._check_conversation()

        if not await self.wait_for(sel_in, float(self.cfg.get("ready_timeout", 20))):
            raise RuntimeError(self._missing or f"输入框一直没出现：{sel_in}")

        before = await self.eval(self._read_js(sel_reply)) or ""
        typed = await self.type_text(sel_in, text)
        if typed != "ok":
            raise RuntimeError({
                "missing": self._missing or f"找不到输入框：{sel_in}",
                "mismatch": f"输入框 {sel_in} 里的内容和要发的不一致——可能被框架拦了或者有字数限制",
            }.get(typed, f"写不进输入框 {sel_in}：{typed}"))

        # 发送键禁用 = 编辑器没认可这次输入（DOM 有字、model 还是空）。
        # 这时候点它、按回车都没用，早点说清楚，别让人干等 300 秒超时。
        if sel_send and await self.send_disabled(sel_send):
            raise RuntimeError(
                f"文字写进去了，但发送键（{sel_send}）仍是禁用状态——"
                f"输入框所在编辑器没认可这次输入。多半是页面里的受控编辑器"
                f"（React/Lexical 这类）拦掉了非原生输入，需要改用 CDP Input 通道。")

        sent = False
        if sel_send:
            sent = await self.click_real(sel_send)
        if not sent:
            await self.press_enter()

        # 发出去之后输入框通常会被清空；没清空就再补一次回车，然后判定失败。
        # 不然会一直等到 timeout，用户只看到「卡着」。
        await asyncio.sleep(1.2)
        left = (await self.eval(self._read_input_js(sel_in)) or "").strip()
        if left == text.strip():
            await self.press_enter()
            await asyncio.sleep(1.2)
            left = (await self.eval(self._read_input_js(sel_in)) or "").strip()
            if left == text.strip():
                raise RuntimeError(
                    "消息没发出去：输入框里的字还在，发送键也点过了。"
                    "看看是不是发送键选择器不对，或者这个对话处于只读/忙碌状态。")

        deadline = time.time() + float(self.cfg.get("timeout", 180))
        settle = float(self.cfg.get("settle", 1.5))
        emitted = 0
        cur = ""
        last_change = time.time()

        while time.time() < deadline:
            await asyncio.sleep(float(self.cfg.get("poll", 0.4)))
            cur = await self.eval(self._read_js(sel_reply)) or ""
            new = self._diff(before, cur)
            if len(new) > emitted:
                delta = new[emitted:]
                emitted = len(new)
                last_change = time.time()
                if on_chunk:
                    ret = on_chunk(delta)
                    if asyncio.iscoroutine(ret):
                        await ret
            elif emitted and time.time() - last_change >= settle:
                break

        return self._diff(before, cur).strip()
