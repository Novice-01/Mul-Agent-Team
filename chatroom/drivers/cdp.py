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

    def _type_js(self, sel: str, text: str) -> str:
        """把文字写进输入框。三种情况分开处理，别硬套 input 的 value setter。

        - textarea / input：走 value setter，React 才认这次改动
        - contenteditable（现在很多聊天框都是）：没有 value 属性，
          硬调 HTMLInputElement 的 setter 会抛 Illegal invocation
        - 其它：退回 textContent
        返回值带状态，好让调用方分清「找不到」和「写不进去」。
        """
        return f"""(()=>{{
  const el=document.querySelector({json.dumps(sel)});
  if(!el) return 'missing';
  const text={json.dumps(text)};
  el.focus();
  if (el.isContentEditable) {{
    const s=window.getSelection(), r=document.createRange();
    r.selectNodeContents(el); s.removeAllRanges(); s.addRange(r);
    let ok=false;
    try {{ ok=document.execCommand('insertText', false, text); }} catch(e) {{ ok=false; }}
    if (!ok || (el.innerText||'').trim() !== text.trim()) {{
      el.textContent = text;
    }}
    el.dispatchEvent(new InputEvent('input',{{bubbles:true,cancelable:true,inputType:'insertText',data:text}}));
    return (el.innerText||'').length ? 'ok' : 'empty';
  }}
  if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) {{
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto,'value').set;
    setter.call(el, text);
    el.dispatchEvent(new Event('input',{{bubbles:true}}));
    return el.value === text ? 'ok' : 'mismatch';
  }}
  el.textContent = text;
  el.dispatchEvent(new InputEvent('input',{{bubbles:true,inputType:'insertText',data:text}}));
  return 'ok';
}})()"""

    def _click_js(self, sel: str) -> str:
        return f"(()=>{{const b=document.querySelector({json.dumps(sel)});if(!b)return false;b.click();return true}})()"

    def _enter_js(self, sel: str) -> str:
        return f"""(()=>{{
  const el=document.querySelector({json.dumps(sel)});
  if(!el) return false;
  for (const type of ['keydown','keypress','keyup']) {{
    el.dispatchEvent(new KeyboardEvent(type,{{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true}}));
  }}
  return true;
}})()"""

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
        typed = await self.eval(self._type_js(sel_in, text))
        if typed != "ok":
            raise RuntimeError({
                "missing": self._missing or f"找不到输入框：{sel_in}",
                "empty": f"输入框 {sel_in} 里没写进内容（可能是只读或还没挂载完）",
                "mismatch": f"输入框 {sel_in} 拒绝这次赋值，可能被框架拦了",
            }.get(typed, f"写不进输入框 {sel_in}：{typed}"))

        sent = False
        if sel_send:
            sent = bool(await self.eval(self._click_js(sel_send)))
        if not sent:
            await self.eval(self._enter_js(sel_in))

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
