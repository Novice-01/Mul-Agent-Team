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

from md_extract import blocks_to_markdown, placeholder_js, read_js


def list_targets(cdp_url: str) -> list:
    with urllib.request.urlopen(cdp_url.rstrip("/") + "/json", timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def pick_target(targets: list, match: str = "") -> dict | None:
    pages = [t for t in targets if t.get("type") == "page"]
    # about:blank 是 Chrome 启动时自带的空白页，谁都不是。有真页面时不能选它，
    # 否则会连上一个永远没有输入框的标签页。
    pages.sort(key=lambda t: 1 if (t.get("url") or "").startswith("about:") else 0)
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
        # 结构化抽取（DOM → markdown）。没有 reply 选择器时不启用：
        # 那种情况是整页差分，把 body 抽成 markdown 既慢又容易把页面框架
        # 的文字（按钮、标题栏）一起带进来。
        self.structured = bool(cfg.get("reply")) and bool(cfg.get("structured", True))
        self.last_fmt = "plain"  # 上一次 run 输出的格式，交给上层落库
        # 上一次 ask 的关键数字。返回空串时全靠这几个数定位：是根本没发出去、
        # 是 reply 选择器没命中、还是等太久被 deadline 截断。
        self.last_stats: dict = {}
        # ask 自己也要互斥。上层 dispatch 有 per-agent 标记，但测试/面板可能
        # 绕过它直接调 ask；一条 WebSocket 上并发两个 ask 会串回复。
        self.ask_lock = asyncio.Lock()

    # ---------------------------------------------------------- 连接
    async def connect(self) -> "CDPDriver":
        """连上目标页面。

        没配 match 时不能盲取 pages[0]：一个应用常有好几个 page
        （设置、欢迎页、正在跑的那个对话），打错页面就是「找不到输入框」。
        所以有 input 选择器时，挨个连上去问一句「你这儿有这个元素吗」，
        第一个答「有」的就是它；都没有才退回 pages[0]。

        要留出重试时间：应用刚带 --remote-debugging-port 启动的那几秒，
        页面还是空的（about:blank），一次性探完就会认错页面，之后每次
        发送都报「找不到输入框」。所以探不到就等一会儿再探，最多等
        connect_timeout 秒（默认 8）。
        """
        sel = self.cfg.get("input") or ""
        deadline = time.time() + float(self.cfg.get("connect_timeout") or 8)
        tried: list[str] = []
        target = None

        while True:
            targets = [t for t in list_targets(self.cfg["cdp_url"]) if t.get("type") == "page"]
            if not targets:
                raise RuntimeError(f"{self.cfg['cdp_url']} 上没有可用页面")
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

            if target or time.time() >= deadline:
                break
            await asyncio.sleep(0.35)

        if not target:
            # 一个都没有：连回默认页，让 ask() 报出具体是哪个选择器没命中
            target = pick_target(targets, self.cfg.get("match", ""))
            if not target:
                raise RuntimeError(f"{self.cfg['cdp_url']} 上没有可用页面")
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
        """读选择器命中的全部节点并拼接。

        原来用 querySelector 只取第一个——reply 选择器形如
        `[data-assistant-content="true"]`，对话里每条助手回复都命中它，
        于是**永远读到最早的那条**：新回复出现后文本不变，diff 为空，
        ask() 一路等到 timeout（300 s）才返回「无输出」。
        改成拼接全部命中节点，新内容就落在末尾，diff 才看得见。

        空节点必须剔掉。聊天窗收到任务后会先挂一个空壳（执行中/准备中的
        气泡），正文还是空字符串；拼接时它只贡献一个换行符，diff 于是有了
        1 个字符的「增长」，settle 一到就提前收工，交出去的是空白——落库成
        「(无输出)」（WorkBuddy 那句空回复就是这么来的）。

        带字的壳同样要剔掉：只 filter 空白挡不住写着「执行中」的占位气泡。
        占位识别和结构化抽取共用 md_extract.placeholder_js 那一段，两边
        口径必须一致，否则 innerText 觉得是正文、markdown 觉得不是，
        流式显示和最终落库就对不上了。
        """
        skip = self.cfg.get("skip_reply")
        return f"""(()=>{{const ns=document.querySelectorAll({json.dumps(sel)});
  {placeholder_js(skip)}
  if(!ns.length) return '';
  // 只判断根节点不够：reply 选择器命中的常是容器，占位壳是它的子节点，
  // 子节点的文字会通过父节点的 innerText 混进来。先把占位子树藏起来再读。
  const out=[];
  const PHSEL='[data-placeholder],[data-skeleton],[data-loading],[data-thinking],[data-busy]';
  for(let i=0;i<ns.length;i++){{
    if(isPlaceholder(ns[i])) continue;
    const found=new Set(ns[i].querySelectorAll(PHSEL));
    for(let j=0;j<SKIPSEL.length;j++){{
      try{{
        const more=ns[i].querySelectorAll(SKIPSEL[j]);
        for(let k=0;k<more.length;k++) found.add(more[k]);
      }}catch(e){{}}
    }}
    // 藏之前记下原值：还原时不能一律设成 ''，那会覆盖样式表里的 display
    const saved=[];
    found.forEach(el=>{{ saved.push([el, el.style.display]); el.style.display='none'; }});
    const t=ns[i].innerText||'';
    saved.forEach(p=>{{ p[0].style.display=p[1]; }});
    if(t.trim()) out.push(t);
  }}
  return out.join('\\n');}})()"""

    def _read_input_js(self, sel: str) -> str:
        """读输入框里的内容：textarea/input 用 value，contenteditable 用 innerText。

        WorkBuddy 的聊天框是 Slate 编辑器，空的时候 placeholder 是真实 DOM
        节点（`data-slate-placeholder`），innerText 会把「今天帮你做些什么？」
        一起读出来——于是「空输入框」看起来永远有内容，发送后的清空确认
        全部误判。读之前先把 placeholder 藏起来，读完再放回去。
        """
        return f"""(()=>{{const e=document.querySelector({json.dumps(sel)});
  if(!e) return '';
  if (typeof e.value === 'string') return e.value;
  const ph = e.querySelectorAll('[data-slate-placeholder="true"], [data-placeholder]');
  const saved = [];
  ph.forEach(n => {{ saved.push(n.style.display); n.style.display = 'none'; }});
  const t = e.innerText || '';
  ph.forEach((n, i) => {{ n.style.display = saved[i]; }});
  return t;}})()"""

    def _click_js(self, sel: str) -> str:
        return f"(()=>{{const b=document.querySelector({json.dumps(sel)});if(!b)return false;b.click();return true}})()"

    def diag(self) -> str:
        """上一次 ask 为什么是空的——给用户看的一句话。"""
        s = self.last_stats or {}
        if not s:
            return "驱动还没跑过"
        parts = [f"回复区 {s.get('reply')}"
                 f"（读前 {s.get('before', 0)} 字，读后 {s.get('cur', 0)} 字，"
                 f"新增 {s.get('emitted', 0)} 字，用了 {s.get('seconds', 0)} 秒）"]
        if not s.get("sent"):
            parts.append("消息没有确认送达")
        elif s.get("cur") == s.get("before"):
            parts.append("页面内容一个字符都没变：要么 reply 选择器圈错了区域，"
                         "要么这条消息根本没进对话")
        else:
            parts.append("页面变了但没抽出新正文：检查 reply 选择器是否把"
                         "「执行中」这类占位壳也算了进去")
        return "；".join(parts)

    async def read_markdown(self, sel: str) -> str | None:
        """把回复区读成 markdown。失败返回 None，由调用方退回 innerText。

        为什么单独一次求值、而不是在流式循环里一直读：
        流式阶段要的是「又多了几个字」，innerText 又快又稳；结构化抽取要
        遍历整棵子树，每 0.4 秒做一次纯属浪费。更重要的是，流式过程中页面
        还没定稿（表格在重排、代码高亮在补 span），这时候拼出来的 markdown
        会闪、会重复。所以只在开头和结尾各抽一次。
        """
        raw = await self.eval(read_js(sel, self.cfg.get("skip_reply")))
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            blocks = json.loads(raw)
        except Exception:
            return None
        if not isinstance(blocks, list):
            return None
        return blocks_to_markdown(blocks)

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

        got = self._clean(await self.eval(self._read_input_js(sel)))
        return "ok" if got == self._clean(text) else "mismatch"

    async def click_real(self, sel: str) -> bool:
        """用真实鼠标事件点击元素中心。

        JS 的 el.click() 只派发 click，很多组件监听的是 pointerdown/mousedown，
        或者判断 event.isTrusted，于是点了等于没点。
        """
        box = await self.eval(f"""(()=>{{const e=document.querySelector({json.dumps(sel)});
  if(!e) return null; e.scrollIntoView({{block:'center', inline:'center'}}); return true;}})()""")
        if not box:
            return False
        await asyncio.sleep(0.05)
        # 先滚进视口再取坐标：鼠标事件是按视口坐标派发的，元素在折叠线以下
        # 时算出来的 y 会超出视口，点下去打在空处——表现是「发送键点过了，
        # 文字还留在输入框里」。
        box = await self.eval(f"""(()=>{{const e=document.querySelector({json.dumps(sel)});
  if(!e) return null; const r=e.getBoundingClientRect();
  if (r.width<=0 || r.height<=0) return null;
  const x=r.x+r.width/2, y=r.y+r.height/2;
  if (x<0 || y<0 || x>innerWidth || y>innerHeight) return null;
  return [x, y];}})()""")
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

    async def press_key(self, key: str, code: str = "", vk: int = 0) -> None:
        base = {"key": key, "code": code or key,
                "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}
        await self.call("Input.dispatchKeyEvent", {"type": "keyDown", **base})
        await self.call("Input.dispatchKeyEvent", {"type": "keyUp", **base})

    async def _count(self, sel: str) -> int:
        if not sel:
            return 0
        try:
            return int(await self.eval(f"document.querySelectorAll({json.dumps(sel)}).length") or 0)
        except Exception:
            return 0

    async def _last_user_text(self, sel: str) -> str:
        """读最后一条用户消息的正文。

        用来判断「这句话到底进没进列表」——比数气泡个数可靠：消息列表是
        虚拟滚动，顶部旧气泡被卸载后总数可能不变甚至变少，原来的
        `count > count_before` 会把已经发出去的消息判成被吞，然后重发。
        """
        if not sel:
            return ""
        try:
            raw = await self.eval(f"""(()=>{{const n=document.querySelectorAll({json.dumps(sel)});
  if(!n.length) return "";
  const e=n[n.length-1];
  return (e.innerText || e.textContent || "");}})()""")
            return self._clean(raw or "")
        except Exception:
            return ""

    async def clear_input(self, sel: str) -> str:
        """清空输入框。同样走真实按键，别直接改 DOM（会破坏编辑器 model）。

        Input.insertText('') 是没用的——空字符串不产生编辑动作，得发删除键。
        """
        await self.eval(f"""(()=>{{const e=document.querySelector({json.dumps(sel)});
  if(!e) return false;
  e.focus();
  if (e.isContentEditable) {{
    const r=document.createRange(); r.selectNodeContents(e);
    const s=window.getSelection(); s.removeAllRanges(); s.addRange(r);
  }} else if (typeof e.select === 'function') {{ e.select(); }}
  return true;}})()""")
        await self.press_key("Backspace", "Backspace", 8)
        await self.press_key("Delete", "Delete", 46)
        return self._clean(await self.eval(self._read_input_js(sel)))

    @staticmethod
    def _clean(s: str) -> str:
        """比较内容前先洗一遍：contenteditable 清空后常留 \\ufeff / \\u200b
        这类零宽字符，看起来是空的，字符串比较却是非空——会把「已清空」
        误判成「没发出去」。"""
        return (s or "").replace("\ufeff", "").replace("\u200b", "").strip()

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

    async def _send_once(self, sel_in: str, sel_send: str, sel_user: str, text: str,
                         precheck: bool = False) -> bool:
        """写进去、点发送，返回「这条消息是否真的进了对话列表」。

        返回 False 只代表「大概率被吞了」，交给调用方重试；写不进去、发送键
        禁用这类硬错误直接抛，因为没有重试的必要。

        判定「进没进列表」用两个口径：
          1. 用户气泡数 +1；
          2. 最后一条用户气泡的正文就是这句话。
        只认第 1 条会误判并重发——虚拟列表滚上去会把旧气泡卸载，计数原地
        不动甚至变少，于是「已经发出去了」被判成「被吞」，同一句话连发四遍。
        """
        n_before = await self._count(sel_user) if sel_user else 0
        user_before = await self._last_user_text(sel_user) if sel_user else ""

        # 重试进来时先看上一轮是不是其实已经发进去了——列表里已经有这句话，
        # 就不要再输入一遍，否则用户会连收好几条同样的任务。
        tail = self._clean(text)[:24]
        if precheck and tail and tail in user_before:
            return True

        typed = await self.type_text(sel_in, text)
        if typed != "ok":
            raise RuntimeError({
                "missing": self._missing or f"找不到输入框：{sel_in}",
                "mismatch": f"输入框 {sel_in} 里的内容和要发的不一致——可能被框架拦了或者有字数限制",
            }.get(typed, f"写不进输入框 {sel_in}：{typed}"))

        # 发送键禁用 = 编辑器没认可这次输入（DOM 有字、model 还是空）。
        # 这时候点它、按回车都没用，早点说清楚。
        if sel_send and await self.send_disabled(sel_send):
            raise RuntimeError(
                f"文字写进去了，但发送键（{sel_send}）仍是禁用状态——"
                f"输入框所在编辑器没认可这次输入。多半是页面里的受控编辑器"
                f"拦掉了非原生输入，需要改用 CDP Input 通道。")

        sent = await self.click_real(sel_send) if sel_send else False
        if not sent:
            await self.press_enter()

        # 发出去之后输入框通常会被清空；没清空就再补一次回车，然后判定失败。
        await asyncio.sleep(1.2)
        left = self._clean(await self.eval(self._read_input_js(sel_in)))
        if left == self._clean(text):
            await self.press_enter()
            await asyncio.sleep(1.2)
            left = self._clean(await self.eval(self._read_input_js(sel_in)))
            if left == self._clean(text):
                raise RuntimeError(
                    "消息没发出去：输入框里的字还在，发送键也点过了。"
                    "看看是不是发送键选择器不对，或者这个对话处于只读状态。")

        if not sel_user:
            return True
        await asyncio.sleep(0.8)
        if await self._count(sel_user) > n_before:
            return True

        # 口径 2：计数没涨不代表没发出去。虚拟滚动下旧气泡会被卸载，总数
        # 可能原地不动，甚至比发送前更少。改看最后一条用户消息的正文。
        # 只要最后一条用户气泡里出现了这句话（哪怕是上一轮重试发进去的），
        # 就认定已送达——宁可漏发一次让用户重说，也不要重复刷屏。
        last = await self._last_user_text(sel_user)
        if tail and tail in last:
            return True

        # 口径 3（「对方已经在回复就算发送成功」）故意不做：对话正在生成时
        # 回复区本来就在长，拿它当证据会把「消息被吞」误判成「已送达」，
        # 用户等半天拿到的是上一轮的答复。宁可重试，也不能静默丢消息。
        return False

    async def ask(self, text: str, on_chunk=None) -> str:
        # 整段（写入 → 点击 → 等回复 → 抽取）都得独占：中间任何一次并发
        # 输入都会打断生成，或者把别人的回复算进自己的结果。
        async with self.ask_lock:
            return await self._ask(text, on_chunk)

    async def _ask(self, text: str, on_chunk=None) -> str:
        if not self.ws:
            await self.connect()
        started = time.time()
        self.last_stats = {"reply": self.cfg.get("reply") or "body", "sent": False}

        sel_in = self.cfg["input"]
        sel_send = self.cfg.get("send", "")
        sel_reply = self.cfg.get("reply") or "body"

        await self._check_conversation()

        if not await self.wait_for(sel_in, float(self.cfg.get("ready_timeout", 20))):
            raise RuntimeError(self._missing or f"输入框一直没出现：{sel_in}")

        before = await self.eval(self._read_js(sel_reply)) or ""
        # 结构化读取的基线。要和结尾那次抽取用同一个口径（都是 markdown），
        # 否则拿 innerText 的基线和 markdown 的结果做差分，前缀对不上，
        # 会把上一轮的整段答复当成新内容再推一遍。
        before_md = await self.read_markdown(sel_reply) if self.structured else None
        sel_user = self.cfg.get("user_msg") or ""

        # 对话正在生成回复时，输入会被吃掉：框清空了，列表里什么都没多。
        # 这时候硬发只会白等。所以「写→发→确认进了列表」放进重试循环，
        # 等对方空下来再发（默认最多等 send_wait 秒）。
        wait = float(self.cfg.get("send_wait", 90))
        end = time.time() + wait
        attempt = 0
        while True:
            ok = await self._send_once(sel_in, sel_send, sel_user, text,
                                       precheck=attempt > 0)
            attempt += 1
            if ok:
                self.last_stats["sent"] = True
                break
            if time.time() >= end:
                raise RuntimeError(
                    f"消息被吞了：输入框清空了，但对话列表里没有多出这条消息"
                    f"（{sel_user} 还是 {await self._count(sel_user)} 条），"
                    f"已经等了 {wait:.0f} 秒。这个对话多半一直在生成回复——"
                    f"等它空下来，或者换一个空闲的对话再派活。")
            await asyncio.sleep(3)

        deadline = time.time() + float(self.cfg.get("timeout", 180))
        settle = float(self.cfg.get("settle", 1.5))
        # 空白不算答复：占位壳被重置成空、或者答案还没开始出字时，读到的一定
        # 是空白。这时候不能按 settle 收工——收工交出去的就是一句空话。最多
        # 再等 empty_grace 秒（默认 120）就认命返回空，别把 300 秒全耗光。
        empty_grace = float(self.cfg.get("empty_grace", 120))
        empty_since = 0.0
        emitted = 0
        cur = ""
        last_change = time.time()

        while time.time() < deadline:
            await asyncio.sleep(float(self.cfg.get("poll", 0.4)))
            cur = await self.eval(self._read_js(sel_reply)) or ""
            new = self._diff(before, cur)
            if new.strip() and len(new) > emitted:
                delta = new[emitted:]
                emitted = len(new)
                last_change = time.time()
                empty_since = 0.0
                if on_chunk:
                    ret = on_chunk(delta)
                    if asyncio.iscoroutine(ret):
                        await ret
            elif not new.strip():
                if emitted and not empty_since:
                    empty_since = time.time()
                if emitted and empty_since and time.time() - empty_since >= empty_grace:
                    break
            elif emitted and time.time() - last_change >= settle:
                break

        self.last_stats.update(
            before=len(before), cur=len(cur), emitted=emitted,
            seconds=round(time.time() - started, 1),
        )
        text = self._diff(before, cur).strip()
        if not self.structured:
            self.last_fmt = "plain"
            return text

        # 结尾再抽一次结构化文本：这次才是「原样」的答复。
        # 抽取失败（页面改版、脚本报错）就退回 innerText——宁可少格式，
        # 也不能因为我的规则不认识新版 DOM 就交白卷。
        after_md = await self.read_markdown(sel_reply)
        if after_md is not None:
            final = self._diff(before_md or "", after_md).strip()
            if final:
                self.last_fmt = "markdown"
                return final
        self.last_fmt = "plain"
        return text
