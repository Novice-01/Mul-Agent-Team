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

try:  # 包内导入（服务端）；单独跑本文件时退回同目录导入
    from drivers.profiles import is_page_wide
except ImportError:  # pragma: no cover
    from profiles import is_page_wide

# 结构化抽取用的临时标记：先让 _read_js 圈出「这一轮」的节点，再按标记读。
# 用属性而不是再写一遍筛选逻辑——两份口径一旦漂移，markdown 和流式文本就会
# 说的是两段不同的话。
_PICK_MARK = "data-agentroom-pick"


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

    def _read_js(self, sel: str, scope_user: str = "", exclude=None,
                 mark: str = "") -> str:
        """读回复节点并拼接。

        三件事必须同时成立，缺一个就会读到别人的话：

        1. **拼接全部命中节点**，不能只取 querySelector 的第一个。
           reply 形如 `[data-assistant-content="true"]`，每条回复都命中它；
           只取第一个等于永远读最早那条，新回复出现后文本不变、diff 为空，
           ask() 一路等到 timeout 才返回「无输出」。

        2. **按位置锚定到「最后一条用户气泡之后」**（scope_user）。
           整段差分在真实对话里会串台：消息发出去时上一轮还在吐字，差分看到
           的「新增文字」其实是上一轮的答复，于是问 A 答 B。

        3. **锚不住时按「发送前就存在的节点」排除**（exclude）。
           虚拟列表会把滚出视口的消息卸载，锚点气泡可能中途消失——这时候
           退回「整列节点 - 发送前的那些」，仍然只留下这一轮新冒出来的节点。
           注意 exclude 只在锚点失效时生效，否则内容恰好相同的答复会被误杀。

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
        sel_j = json.dumps(sel, ensure_ascii=False)
        user_j = json.dumps(scope_user or "", ensure_ascii=False)
        ex = json.dumps([str(x).strip() for x in (exclude or [])], ensure_ascii=False)
        mark_j = json.dumps(mark or "", ensure_ascii=False)
        return f"""(()=>{{const U={user_j},R={sel_j},EX={ex},MARK={mark_j};
  {placeholder_js(skip)}
  if(MARK) document.querySelectorAll('['+MARK+']').forEach(e=>e.removeAttribute(MARK));
  let all=null, start=0, anchored=false;
  if(U){{
    all=document.querySelectorAll(U+','+R);
    let last=-1;
    for(let i=0;i<all.length;i++){{
      try{{if(all[i].matches(U))last=i;}}catch(e){{}}
    }}
    if(last>=0){{start=last+1;anchored=true;}}
  }}
  if(!anchored){{ all=document.querySelectorAll(R); start=0; }}
  if(!all||!all.length) return '';
  // 只判断根节点不够：reply 选择器命中的常是容器，占位壳是它的子节点，
  // 子节点的文字会通过父节点的 innerText 混进来。先把占位子树藏起来再读。
  const out=[];
  const PHSEL='[data-placeholder],[data-skeleton],[data-loading],[data-thinking],[data-busy]';
  for(let i=start;i<all.length;i++){{
    const nd=all[i];
    let isR=true;
    try{{ isR = nd.matches(R); }}catch(e){{}}
    if(!isR) continue;
    if(isPlaceholder(nd)) continue;
    // 黑名单比对用「没藏过子节点」的原始文本，和 _node_texts_js 的口径一致；
    // 交出去的 t 才是藏掉占位/过程面板之后的正文。
    const rawv=(nd.innerText||'').trim();
    if(!anchored && rawv && EX.indexOf(rawv)>=0) continue;
    const found=new Set(nd.querySelectorAll(PHSEL));
    for(let j=0;j<SKIPSEL.length;j++){{
      try{{
        const more=nd.querySelectorAll(SKIPSEL[j]);
        for(let k=0;k<more.length;k++) found.add(more[k]);
      }}catch(e){{}}
    }}
    // 藏之前记下原值：还原时不能一律设成 ''，那会覆盖样式表里的 display
    const saved=[];
    found.forEach(el=>{{ saved.push([el, el.style.display]); el.style.display='none'; }});
    const t=nd.innerText||'';
    saved.forEach(p=>{{ p[0].style.display=p[1]; }});
    const v=t.trim();
    if(!v) continue;
    if(MARK) nd.setAttribute(MARK,'1');
    out.push(t);
  }}
  return out.join('\\n');}})()"""

    @staticmethod
    def _node_texts_js(sel: str) -> str:
        """列出每个命中节点的原始正文，用来做「发送前快照」。

        和 _read_js 里的黑名单比对必须是同一口径（都是未加工的 innerText），
        否则历史节点一个都对不上，黑名单等于没写。
        """
        return ("(()=>{const ns=document.querySelectorAll("
                + json.dumps(sel, ensure_ascii=False)
                + ");const out=[];for(let i=0;i<ns.length;i++){"
                  "const t=(ns[i].innerText||'').trim();if(t)out.push(t);}return out;})()")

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
        limit = float(self.cfg.get("timeout") or 180)
        if not s.get("sent"):
            parts.append("消息没有确认送达")
        elif s.get("emitted", 0) == 0 and s.get("seconds", 0) >= limit * 0.9:
            # 常见于「这一轮本来就慢」：等了 300 秒没读到正文，不代表消息丢了。
            # 说清楚是超时，并给出下一步，别让人以为是选择器配错了。
            parts.append(f"等满 {limit:.0f} 秒仍没读到正文（超时）：这一轮可能还在跑，"
                         f"把 timeout 调大（现在 {limit:.0f} 秒）再看；如果确实没进对话，"
                         f"就查发送键和输入框选择器")
        elif s.get("cur") == s.get("before"):
            parts.append("页面内容一个字符都没变：要么 reply 选择器圈错了区域，"
                         "要么这条消息根本没进对话")
        else:
            parts.append("页面变了但没抽出新正文：检查 reply 选择器是否把"
                         "「执行中」这类占位壳也算了进去")
        return "；".join(parts)

    async def read_markdown(self, sel: str, scope_user: str = "",
                            exclude=None) -> str | None:
        """把回复区读成 markdown。失败返回 None，由调用方退回 innerText。

        为什么单独一次求值、而不是在流式循环里一直读：
        流式阶段要的是「又多了几个字」，innerText 又快又稳；结构化抽取要
        遍历整棵子树，每 0.4 秒做一次纯属浪费。更重要的是，流式过程中页面
        还没定稿（表格在重排、代码高亮在补 span），这时候拼出来的 markdown
        会闪、会重复。所以只在开头和结尾各抽一次。

        取哪些节点必须和 _read_js 完全一致（同锚点、同黑名单），否则结构化
        抽取会把整列历史回复都拼进来。做法是先让 _read_js 把这批节点打上
        临时标记，再按标记读——两边的筛选逻辑只写一份。
        """
        await self.eval(self._read_js(sel, scope_user, exclude, mark=_PICK_MARK))
        raw = await self.eval(read_js("[" + _PICK_MARK + '="1"]',
                                      self.cfg.get("skip_reply")))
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

    async def _busy(self) -> bool:
        """页面是不是正在生成回复。没配 busy 选择器就一律当空闲。"""
        sel = (self.cfg.get("busy") or "").strip()
        if not sel:
            return False
        return bool(await self.eval(f"""(()=>{{const e=document.querySelector({json.dumps(sel)});
  if(!e) return false;
  const r=e.getBoundingClientRect(); const cs=getComputedStyle(e);
  return r.width>0 && r.height>0 && cs.display!=='none' && cs.visibility!=='hidden';}})()"""))

    # ---------------------------------------------------------- 等用户选择
    #
    # 遇到「让你选 A 还是 B」这种卡片时，正文是停住的：agent 在等人，不是在
    # 生成。不认出这一状态的话，手机端只能看到「执行中」，一路等到 timeout，
    # 最后拿到半截话——而人是被卡在这台 Mac 前面的。
    #
    # WorkBuddy 的选择卡片是 BEM 命名，未作答时带 `--waiting`：
    # `.ask-user-question--waiting` 里有 `__title`（题面）和若干按钮（选项）。
    # 这里不硬点某个具体类名：不同工具的卡片结构不一样，只做「把卡片里所有
    # 可点的文字抓出来」，用户在手机上点了哪个，就按同样的顺序点回去。

    def _ask_js(self) -> str:
        """抓卡片题面和选项的 JS。两处（读、点）必须同一套筛选顺序。"""
        sel = (self.cfg.get("ask") or "").strip()
        clickable = self.cfg.get("ask_click") or 'button,[role="button"],li'
        return f"""(() => {{
  const el = document.querySelector({json.dumps(sel)});
  if (!el) return null;
  const r = el.getBoundingClientRect();
  if (!(r.width > 0 && r.height > 0)) return null;
  const t = el.querySelector('.ask-user-question__title');
  const question = ((t ? t.innerText : el.innerText) || '').trim().slice(0, 500);
  const seen = new Set(), options = [];
  el.querySelectorAll({json.dumps(clickable)}).forEach(b => {{
    const s = ((b.innerText || '').trim()).replace(/\\s+/g, ' ').slice(0, 120);
    if (!s || seen.has(s)) return;
    seen.add(s); options.push(s);
  }});
  return JSON.stringify({{question: question, options: options}});
}})()"""

    async def _read_ask(self) -> dict | None:
        """读「等你选择」的卡片；没有（或没配 ask 选择器）返回 None。"""
        if not (self.cfg.get("ask") or "").strip():
            return None
        raw = await self.eval(self._ask_js())
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    async def _click_option(self, index: int) -> bool:
        """按顺序点第 index 个可点项。顺序必须和 _read_ask 一致。"""
        sel = (self.cfg.get("ask") or "").strip()
        clickable = self.cfg.get("ask_click") or 'button,[role="button"],li'
        js = f"""(() => {{
  const el = document.querySelector({json.dumps(sel)});
  if (!el) return false;
  const seen = new Set(), all = [];
  el.querySelectorAll({json.dumps(clickable)}).forEach(b => {{
    const s = ((b.innerText || '').trim()).replace(/\\s+/g, ' ').slice(0, 120);
    if (!s || seen.has(s)) return;
    seen.add(s); all.push(b);
  }});
  const t = all[{int(index)}];
  if (!t) return false;
  t.scrollIntoView({{block: 'center'}});
  t.click();
  return true;
}})()"""
        return bool(await self.eval(js))

    async def _fill_custom(self, text: str) -> bool:
        """把自定义答案填进选择题卡片里的输入框，尽力而为。

        没有 ask_custom 选择器就返回 False——驱动没法猜哪个输入框是答案框，
        猜错会把文字填到别的地方。配了选择器就找卡片里的 input/textarea 填。
        """
        sel = (self.cfg.get("ask_custom") or "").strip()
        if not sel or not text:
            return False
        js = """(() => {
  const card = document.querySelector(%s);
  if (!card) return false;
  const box = card.querySelector('textarea,input[type="text"],[contenteditable="true"]');
  if (!box) return false;
  const val = %s;
  box.focus();
  if (box.isContentEditable) box.textContent = val;
  else box.value = val;
  box.dispatchEvent(new Event('input', {bubbles: true}));
  box.dispatchEvent(new Event('change', {bubbles: true}));
  return true;
})()""" % (json.dumps(sel), json.dumps(text))
        return bool(await self.eval(js))

    async def _click_dismiss(self) -> bool:
        """跳过/取消这道题，尽力而为。没有 ask_dismiss 选择器就不动。"""
        sel = (self.cfg.get("ask_dismiss") or "").strip()
        if not sel:
            return False
        return bool(await self.eval(
            "(() => { const b = document.querySelector(%s); if (!b) return false;"
            " b.click(); return true; })()" % json.dumps(sel)))

    async def _wait_ask_gone(self, limit: float = 20.0) -> None:
        """点完等卡片消失。它还在的时候读正文，读到的是同一段，白等一轮。"""
        end = time.time() + limit
        while time.time() < end:
            await asyncio.sleep(0.3)
            if not await self._read_ask():
                return

    async def _wait_idle(self) -> None:
        """等到页面不再生成回复。超时就抛错，别把消息排进队列里干等。

        排队比报错更糟：气泡会立刻出现在列表里，看起来「发出去了」，实际
        答复要等上一轮跑完，而这期间的任何读取都可能抓到上一轮的内容。
        """
        if not (self.cfg.get("busy") or "").strip():
            return
        if not await self._busy():
            return
        limit = float(self.cfg.get("busy_wait", self.cfg.get("send_wait", 90)))
        deadline = time.time() + limit
        while time.time() < deadline:
            await asyncio.sleep(1.0)
            if not await self._busy():
                self.last_stats["waited_idle"] = round(time.time() - (deadline - limit), 1)
                return
        raise RuntimeError(
            f"对话正在生成回复，已经等了 {limit:.0f} 秒还没停。这条消息没发出去——"
            f"硬发会被排到队列里，等上一轮跑完才轮到它，中间读到的是上一轮的答复。"
            f"等它跑完再发，或者调大 busy_wait。")

    async def ask(self, text: str, on_chunk=None, on_prompt=None) -> str:
        # 整段（写入 → 点击 → 等回复 → 抽取）都得独占：中间任何一次并发
        # 输入都会打断生成，或者把别人的回复算进自己的结果。
        async with self.ask_lock:
            return await self._ask(text, on_chunk, on_prompt)

    async def _ask(self, text: str, on_chunk=None, on_prompt=None) -> str:
        if not self.ws:
            await self.connect()
        started = time.time()
        self.last_stats = {"reply": self.cfg.get("reply") or "body", "sent": False}

        sel_in = self.cfg["input"]
        sel_send = self.cfg.get("send", "")
        raw_reply = (self.cfg.get("reply") or "").strip()
        sel_reply = raw_reply or "body"

        # 显式把回复区写成整页容器 = 必然串台：页面每重排一次就冒出「新字」，
        # 而那多半是上一轮的答复、时间戳或者工具栏。与其发出一个看似成功的
        # 错答案（用户等十几分钟拿到一段不相关的话），不如当场说清楚改哪儿。
        # 注意区分「没配 reply」（历史写法，允许整页差分）和「配成了整页」。
        if raw_reply and is_page_wide(raw_reply) and not self.cfg.get("allow_page_diff"):
            raise RuntimeError(
                f"回复区选择器是整页容器（{raw_reply}）：差分看到的会是页面重排"
                f"和上一轮答复，问 A 答 B。把它改成本应用真正的回复节点"
                f"（WorkBuddy 用 [data-assistant-content]，用户气泡用 div.cr-self-message）；"
                f"确实想整页差分就显式加 allow_page_diff=true。")

        await self._check_conversation()

        if not await self.wait_for(sel_in, float(self.cfg.get("ready_timeout", 20))):
            raise RuntimeError(self._missing or f"输入框一直没出现：{sel_in}")

        sel_user = self.cfg.get("user_msg") or ""

        # 有用户气泡选择器就按位置锚定读取：只认「我这条消息之后」的回复。
        # 锚不上（选择器没命中，或者页面结构不认识）就退回整段差分。
        scoped = False
        before_texts: list[str] = []
        if sel_user:
            scoped = (await self._count(sel_user)) > 0

        before = "" if scoped else (await self.eval(self._read_js(sel_reply)) or "")
        # 结构化读取的基线。要和结尾那次抽取用同一个口径（都是 markdown），
        # 否则拿 innerText 的基线和 markdown 的结果做差分，前缀对不上，
        # 会把上一轮的整段答复当成新内容再推一遍。锚定模式下不需要基线。
        before_md = (None if scoped else
                     (await self.read_markdown(sel_reply) if self.structured else None))

        # 锚定模式下顺手记一份「发送前就存在的回复」。虚拟列表会把滚出视口的
        # 用户气泡卸载，锚点可能中途消失——那时靠这份黑名单把历史回复排掉。
        if scoped:
            before_texts = [t.strip() for t in
                            (await self.eval(self._node_texts_js(sel_reply)) or []) if t.strip()]

        # 生成中发消息会被塞进队列：气泡虽然立刻出现，答复却要等上一轮结束，
        # 中间还夹着上一轮的长回复。先等它空下来再发，比事后补救可靠得多。
        # 没有配置 busy 选择器就跳过这一步（别的驱动未必有这个状态位）。
        await self._wait_idle()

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
        # 正文停长不等于说完了。模型调工具、或者写完一段转去思考时，正文会
        # 静默十几秒到几分钟；这时候按 settle 收工，交出去的就是半截话
        # （12-04 00:24 那条只剩 39 字就是这么来的）。所以停长之后还要看
        # 页面在不在生成——busy 选择器（`.cr-send-button--stop`）还在就继续等。
        # stall_busy 是「一直说在生成但正文不动」的上限：busy 选择器配错时
        # 不能把每一轮都拖到 timeout。
        stall_busy = float(self.cfg.get("stall_busy", 300))
        stall_since = 0.0
        empty_since = 0.0
        emitted = 0
        cur = ""
        last_change = time.time()

        # 「等你选择」这条通路：ask 选择器 + on_prompt 回调缺一不可。
        # ask_every 控制多久看一次卡片（按轮询次数算，与 poll 保持一致）。
        ask_sel = (self.cfg.get("ask") or "").strip()
        ask_every = max(1, int(float(self.cfg.get("ask_every", 3))))
        polls = 0
        asked_sig = ""      # 已经问过的那张卡（题面 + 选项），同样的卡不重复推

        scope = sel_user if scoped else ""
        exclude = before_texts if scoped else None
        best = ""      # 到目前为止读到的最长正文，锚点失效时靠它兜底
        while time.time() < deadline:
            await asyncio.sleep(float(self.cfg.get("poll", 0.4)))
            # 先看是不是停在「等你选择」上。这一步比读正文多花一次 eval，
            # 没配 ask 选择器就完全跳过；配置了也只每 ask_every 轮做一次。
            if on_prompt and ask_sel:
                polls += 1
                if polls % ask_every == 0:
                    card = await self._read_ask()
                    opts = (card or {}).get("options") or []
                    if opts:
                        sig = (card.get("question") or "") + "\x00" + "\x01".join(opts)
                        if sig != asked_sig:
                            asked_sig = sig
                            self.last_stats["asked"] = True
                            t_wait = time.time()
                            # spec 告诉服务端这道题能不能多选、能不能自定义、能不能跳过。
                            # 驱动只能从卡片文本读选项，结构化能力靠 config 的 ask_spec。
                            spec = dict(self.cfg.get("ask_spec") or {})
                            spec.setdefault("options", opts)
                            # 老驱动/老测试的 on_prompt 只接 (question, options)；
                            # 新服务端接三个参数。用签名探测兼容两种，别硬改测试。
                            import inspect
                            argc = len(inspect.signature(on_prompt).parameters)
                            if argc >= 3:
                                answer = await on_prompt(card.get("question") or "", opts, spec)
                            else:
                                answer = await on_prompt(card.get("question") or "", opts)
                            # 等人回答的时间不算进 timeout：人可能在外面，
                            # 半小时才回也应当能接上，不该判它超时。
                            deadline += time.time() - t_wait
                            last_change = time.time()
                            stall_since = 0.0

                            # 老驱动只会回整数（单选），新服务端可能回 dict。
                            if isinstance(answer, dict):
                                if answer.get("dismiss"):
                                    await self._click_dismiss()
                                    self.last_stats["ask_dismissed"] = True
                                    await self._wait_ask_gone()
                                    last_change = time.time()
                                    continue
                                picked = [int(c) for c in (answer.get("choices") or [])
                                          if 0 <= int(c) < len(opts)]
                                custom = str(answer.get("custom") or "")
                                if custom:
                                    await self._fill_custom(custom)
                            else:
                                try:
                                    picked = [int(answer)] if answer is not None else []
                                except (TypeError, ValueError):
                                    picked = []
                                custom = ""
                            if not picked and not custom:
                                break
                            # 多选逐项点；点完一项卡片可能重绘，索引会变，
                            # 失败就清签名下一轮重问（不静默吞）。
                            click_ok = True
                            for idx in picked:
                                if not await self._click_option(idx):
                                    click_ok = False
                                    break
                            if not click_ok:
                                asked_sig = ""
                                self.last_stats["ask_click_failed"] = True
                                continue
                            self.last_stats["answer"] = picked[0] if picked else -1
                            await self._wait_ask_gone()
                            last_change = time.time()
                        continue
            cur = await self.eval(self._read_js(sel_reply, scope, exclude)) or ""
            if scoped and cur.strip():
                best = cur
            new = cur if scoped else self._diff(before, cur)
            if new.strip() and len(new) > emitted:
                delta = new[emitted:]
                emitted = len(new)
                last_change = time.time()
                empty_since = 0.0
                stall_since = 0.0
                if on_chunk:
                    ret = on_chunk(delta)
                    if asyncio.iscoroutine(ret):
                        await ret
            elif not new.strip():
                # 锚点气泡被虚拟列表卸载时会读回空：别拿空串覆盖已经收到的
                # 正文，否则收尾那一步会把整段答复清掉。
                if emitted and not empty_since:
                    empty_since = time.time()
                if emitted and empty_since and time.time() - empty_since >= empty_grace:
                    break
            elif emitted and time.time() - last_change >= settle:
                # 停长 settle 秒了。页面还在生成就说明话没说完，接着等；
                # 不生成才是真收工。没配 busy 选择器时 _busy() 恒为 False，
                # 行为跟以前一致。
                if await self._busy():
                    if not stall_since:
                        stall_since = last_change
                    if time.time() - stall_since < stall_busy:
                        continue
                    self.last_stats["stall_timeout"] = True
                break

        self.last_stats.update(
            before=len(before), cur=len(cur), emitted=emitted, scoped=scoped,
            seconds=round(time.time() - started, 1),
        )
        text = (best if scoped else self._diff(before, cur)).strip()
        if not self.structured:
            self.last_fmt = "plain"
            return text

        # 结尾再抽一次结构化文本：这次才是「原样」的答复。
        # 抽取失败（页面改版、脚本报错）就退回 innerText——宁可少格式，
        # 也不能因为我的规则不认识新版 DOM 就交白卷。
        after_md = await self.read_markdown(sel_reply, scope, exclude)
        if after_md is not None:
            final = (after_md if scoped else self._diff(before_md or "", after_md)).strip()
            # 结构化结果长度必须和正文量级相当：锚点中途失效、或者标记被页面
            # 重渲染清掉时，抽取可能把整列历史回复一起拼进来。宁可用纯文本。
            if final and (not text or 0.4 * len(text) <= len(final) <= 2.5 * len(text)):
                self.last_fmt = "markdown"
                return final
        self.last_fmt = "plain"
        return text
