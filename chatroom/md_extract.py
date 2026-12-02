"""把 IDE 里的回复 DOM 抽成 markdown。

为什么要单独一层：
    innerText 只给「看起来的纯文本」，加粗、代码围栏、表格对齐、链接地址
    全没了。手机端拿到的就是一堆断行的字，代码块和正文长得一模一样。

做法分两步，故意拆开：
    1. 页面里跑一段 JS（`READ_JS`），把 DOM 走成一串**结构块**（JSON）。
       JS 里不做字符串拼接——在浏览器里拼 markdown 出了错没法查。
    2. Python 的 `blocks_to_markdown` 把结构块拼成 markdown。
       这一段是纯函数，可以在 pytest / 自测里直接喂样例，不用开浏览器。

两条铁律：
    * 抽取失败绝不能导致「什么都没有」。调用方必须能从空结果识别失败，
      退回 innerText（见 cdp.py 的 read_markdown）。
    * 只做「还原」，不做「美化」。原文里没有的东西不许凭空出现。
"""

from __future__ import annotations

import json
from urllib.parse import urlparse

# ---------------------------------------------------------------- 页面侧

# __SEL__ 会在调用时替换成 JSON 过的选择器字符串。
# 注意：这里不要用 f-string，JS 里的花括号会把 Python 的格式化搅乱。
# 占位节点的识别。两个读取口径（innerText 与结构化）共用这一段，
# 免得一边认出了占位、另一边没认出，差分口径又不齐。
#
# 关键：不认文案，只认结构。气泡上写「思考中」还是「执行中」是 UI 的事，
# 换了多少种说法都不该让抓取层跟着改——那样迟早漏掉一种。
PLACEHOLDER_JS = r"""const SKIPSEL=__SKIP__;
function isPlaceholder(el){
  if(!el || el.nodeType!==1) return false;
  for(let i=0;i<SKIPSEL.length;i++){
    try{ if(el.matches(SKIPSEL[i])) return true; }catch(e){}
  }
  // 通用结构信号：明确表示「还没出内容」的属性/类名。
  // 不认 aria-busy：真答复容器生成期间也会挂它，误伤会把整段答复丢掉。
  for(const a of ['data-placeholder','data-skeleton','data-loading','data-thinking','data-busy']){
    if(el.hasAttribute(a)) return true;
  }
  const cn=el.className;
  const cls=String(cn&&cn.baseVal!==undefined?cn.baseVal:(cn||''));
  return /(?:^|[\s_-])(placeholder|skeleton|typing|thinking|generating)(?:[\s_-]|$)/i.test(cls);
}
"""


def placeholder_js(skip: list[str] | str | None = None) -> str:
    """生成占位识别片段。skip 可以是选择器数组，也可以是逗号分隔的字符串。"""
    if isinstance(skip, str):
        skip = [s.strip() for s in skip.split(",") if s.strip()]
    return PLACEHOLDER_JS.replace("__SKIP__", json.dumps(skip or [], ensure_ascii=False))


READ_JS = r"""(()=>{
try{
  const SEL=__SEL__;
__PLACEHOLDER__
  const SKIP={SCRIPT:1,STYLE:1,NOSCRIPT:1,TEMPLATE:1,SVG:1,CANVAS:1,IFRAME:1,OBJECT:1,VIDEO:1,AUDIO:1};
  const INLINE={STRONG:1,B:1,EM:1,I:1,CODE:1,A:1,SPAN:1,DEL:1,S:1,MARK:1,U:1,
                SMALL:1,SUB:1,SUP:1,KBD:1,ABBR:1,CITE:1,Q:1,TIME:1,LABEL:1,IMG:1,FONT:1};
  const norm=s=>String(s==null?'':s).replace(/\u00a0/g,' ').replace(/[ \t\r\n]+/g,' ');

  function inlineNode(node,ctx){
    if(node.nodeType===3){ const v=norm(node.nodeValue); return v.trim()?[Object.assign({v:v},ctx)]:[]; }
    if(node.nodeType!==1) return [];
    if(isPlaceholder(node)) return [];
    const tag=node.tagName;
    if(SKIP[tag]) return [];
    if(tag==='BR') return [{v:'\n'}];
    if(tag==='CODE'||tag==='KBD'){
      const t=String(node.textContent||'').replace(/\u00a0/g,' ');
      return t?[{v:t,code:1}]:[];
    }
    if(tag==='IMG'){
      const alt=node.getAttribute('alt')||node.getAttribute('title')||'';
      return alt?[{v:'['+alt+']'}]:[];
    }
    const c2=Object.assign({},ctx);
    if(tag==='A'){ const h=node.getAttribute('href')||''; if(h) c2.href=h; }
    if(tag==='STRONG'||tag==='B'||tag==='MARK') c2.b=1;
    if(tag==='EM'||tag==='I'||tag==='CITE') c2.i=1;
    if(tag==='DEL'||tag==='S') c2.d=1;
    return inlineChildren(node,c2);
  }

  function inlineChildren(node,ctx){
    const out=[]; const kids=node.childNodes||[];
    for(let i=0;i<kids.length;i++){
      const sub=inlineNode(kids[i],ctx);
      for(let j=0;j<sub.length;j++) out.push(sub[j]);
    }
    return out;
  }

  function codeBlock(pre){
    const code=pre.querySelector('code')||pre;
    let lang='';
    const cls=String(code.className||'')+' '+String(pre.className||'');
    const m=cls.match(/(?:language|lang|highlight)-([A-Za-z0-9_+#.-]{1,20})/);
    if(m) lang=m[1];
    const dl=code.getAttribute('data-language')||pre.getAttribute('data-language');
    if(dl) lang=String(dl);
    let v=String(code.textContent||'').replace(/\u00a0/g,' ');
    v=v.replace(/^\s*\n/,'').replace(/\s+$/,'');
    return {k:'code',lang:lang,v:v};
  }

  function tableBlock(t){
    const rows=[]; let head=0;
    const trs=t.querySelectorAll('tr');
    for(let i=0;i<trs.length;i++){
      const cells=[]; let hasTh=0;
      const cs=trs[i].children;
      for(let j=0;j<cs.length;j++){
        const c=cs[j];
        if(c.tagName!=='TD'&&c.tagName!=='TH') continue;
        if(c.tagName==='TH') hasTh=1;
        cells.push(norm(c.textContent||'').trim().replace(/\|/g,'\\|'));
      }
      if(!cells.length) continue;
      if(hasTh&&!rows.length) head=1;
      rows.push(cells);
    }
    return {k:'table',head:head,rows:rows};
  }

  function listBlock(el,ordered,depth,out){
    let n=1;
    for(let i=0;i<el.children.length;i++){
      const li=el.children[i];
      if(li.tagName!=='LI') continue;
      const parts=[]; const nested=[];
      for(let j=0;j<li.childNodes.length;j++){
        const c=li.childNodes[j];
        if(c.nodeType===3){ const v=norm(c.nodeValue); if(v.trim()) parts.push({v:v}); continue; }
        if(c.nodeType!==1) continue;
        if(isPlaceholder(c)) continue;
        if(c.tagName==='UL'||c.tagName==='OL'){ nested.push(c); continue; }
        if(SKIP[c.tagName]) continue;
        const sub=inlineNode(c,{});
        for(let k=0;k<sub.length;k++) parts.push(sub[k]);
      }
      out.push({k:'li',o:ordered?1:0,n:n++,d:depth,p:parts});
      for(let j=0;j<nested.length;j++){
        listBlock(nested[j],nested[j].tagName==='OL',depth+1,out);
      }
    }
  }

  function walk(node,out,q){
    let buf=[];
    const flush=function(){ if(buf.length){ out.push({k:'p',q:q||0,p:buf}); buf=[]; } };
    const kids=node.childNodes||[];
    for(let i=0;i<kids.length;i++){
      const ch=kids[i];
      if(ch.nodeType===3){ const v=norm(ch.nodeValue); if(v.trim()) buf.push({v:v}); continue; }
      if(ch.nodeType!==1) continue;
      if(isPlaceholder(ch)) continue;
      const tag=ch.tagName;
      if(SKIP[tag]) continue;
      if(tag==='PRE'){ flush(); out.push(codeBlock(ch)); continue; }
      if(tag==='TABLE'){ flush(); out.push(tableBlock(ch)); continue; }
      if(tag==='HR'){ flush(); out.push({k:'hr'}); continue; }
      if(tag==='BLOCKQUOTE'){ flush(); walk(ch,out,(q||0)+1); continue; }
      if(tag==='UL'||tag==='OL'){ flush(); listBlock(ch,tag==='OL',0,out); continue; }
      if(/^H[1-6]$/.test(tag)){ flush(); out.push({k:'h',l:+tag.charAt(1),p:inlineChildren(ch,{})}); continue; }
      if(INLINE[tag]){
        const sub=inlineNode(ch,{});
        for(let k=0;k<sub.length;k++) buf.push(sub[k]);
        continue;
      }
      flush();
      walk(ch,out,q);
    }
    flush();
  }

  const nodes=__NODES__;
  if(!nodes||!nodes.length) return '';
  const out=[];
  for(let i=0;i<nodes.length;i++){
    const nd=nodes[i];
    if(isPlaceholder(nd)) continue;
    if(nd.tagName==='PRE'){ out.push(codeBlock(nd)); continue; }
    if(nd.tagName==='TABLE'){ out.push(tableBlock(nd)); continue; }
    walk(nd,out,0);
  }
  return JSON.stringify(out);
}catch(e){ return ''; }
})()"""


def read_js(selector: str, skip: list[str] | str | None = None,
            nodes_expr: str = "") -> str:
    """生成注入页面的读取脚本。选择器用 JSON 编码，避免引号注入。

    skip 是额外的占位选择器，由驱动配置传入；内置的通用结构信号始终生效。

    nodes_expr 用来换掉「取哪些节点」这一步。默认是 `querySelectorAll(选择器)`，
    但虚拟列表 + 连续对话的场景下（同一个选择器命中历史每一条回复），整段读出来
    再差分是不可靠的——必须让驱动决定「只读这一轮」。表达式由调用方给，这里只
    做字符串替换，不解析。
    """
    body = READ_JS.replace("__PLACEHOLDER__", placeholder_js(skip))
    nodes = nodes_expr.strip() or "document.querySelectorAll(SEL)"
    return (body.replace("__SEL__", json.dumps(selector, ensure_ascii=False))
                .replace("__NODES__", nodes))


# ---------------------------------------------------------------- Python 侧

_SAFE_SCHEMES = ("http", "https", "mailto")


def _safe_href(href: str) -> str:
    """只放行几种协议。

    `javascript:` 这条必须挡在这里而不是只挡在渲染层：markdown 是要落库、
    可能被别的地方读走的，毒链接在数据里躺着就是隐患。
    """
    href = (href or "").strip()
    if not href:
        return ""
    low = href.lower()
    if low.startswith("//"):
        return "https:" + href
    try:
        scheme = urlparse(href).scheme.lower()
    except Exception:
        return ""
    if scheme in _SAFE_SCHEMES:
        return href
    # 没有协议的相对路径（./a/b、#anchor）也放行，但除掉伪协议
    if not scheme and not low.startswith(("javascript:", "data:", "vbscript:")):
        return href
    return ""


def _wrap(text: str, mark: str) -> str:
    """加标记时保住首尾空白，否则 `** foo **` 在某些解析器里不成立。"""
    core = text.strip()
    if not core:
        return text
    lead = text[: len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()):]
    return f"{lead}{mark}{core}{mark}{trail}"


def _merge(parts) -> list[dict]:
    """把属性相同、且在原文里相邻的片段合成一个。

    不合并的话 `<strong>粗</strong><strong>的</strong>` 会拼成
    `**粗****的**`——四个星号连在一起，多数解析器会切错位置，
    渲染出来可能少一个词。合并成 `**粗的**` 就没有歧义了。
    """
    out: list[dict] = []
    for p in parts or []:
        if not isinstance(p, dict):
            continue
        if out and p.get("v") != "\n" and out[-1].get("v") != "\n":
            same = all(out[-1].get(k) == p.get(k) for k in ("href", "b", "i", "d", "code"))
            if same:
                out[-1] = {**out[-1], "v": str(out[-1].get("v") or "") + str(p.get("v") or "")}
                continue
        out.append(dict(p))
    return out


def inline(parts) -> str:
    out: list[str] = []
    for p in _merge(parts):
        if not isinstance(p, dict):
            continue
        v = p.get("v") or ""
        if v == "\n":
            out.append("\n")
            continue
        if not v:
            continue
        if p.get("code"):
            fence = "`"
            while fence in v:
                fence += "`"
            out.append(f"{fence}{v}{fence}")
            continue
        s = v
        if p.get("d"):
            s = _wrap(s, "~~")
        if p.get("i"):
            s = _wrap(s, "*")
        if p.get("b"):
            s = _wrap(s, "**")
        href = _safe_href(p.get("href") or "")
        if href:
            s = f"[{s.strip() or href}]({href})"
        out.append(s)
    text = "".join(out)
    # 行内换行在 markdown 里要有两个空格才是硬换行，否则会被并成一行
    return text.replace("\n", "  \n")


def _quote(text: str, depth: int) -> str:
    if depth <= 0:
        return text
    prefix = "> " * depth
    return "\n".join(prefix + line if line.strip() else prefix.rstrip()
                     for line in text.split("\n"))


def blocks_to_markdown(blocks) -> str:
    """结构块 → markdown。纯函数，方便直接喂样例测试。"""
    buf: list[list[str]] = []       # [kind, text]，kind 用来决定相邻块之间空几行

    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        k = b.get("k")

        if k == "code":
            v = b.get("v") or ""
            if not v.strip():
                continue
            lang = (b.get("lang") or "").strip()
            # 内容里本来就有 ``` 就把围栏加长，否则代码块会被提前截断
            fence = "```"
            while fence in v:
                fence += "`"
            buf.append(["code", f"{fence}{lang}\n{v}\n{fence}"])

        elif k == "table":
            rows = [r for r in (b.get("rows") or []) if r]
            if not rows:
                continue
            width = max(len(r) for r in rows)

            def cell(r, i):
                return (r[i] if i < len(r) else "").strip()

            lines = ["| " + " | ".join(cell(rows[0], i) for i in range(width)) + " |",
                     "| " + " | ".join("---" for _ in range(width)) + " |"]
            for r in rows[1:] if len(rows) > 1 else []:
                lines.append("| " + " | ".join(cell(r, i) for i in range(width)) + " |")
            buf.append(["table", "\n".join(lines)])

        elif k == "h":
            level = b.get("l") or 1
            try:
                level = max(1, min(6, int(level)))
            except Exception:
                level = 2
            text = inline(b.get("p")).strip()
            if text:
                buf.append(["h", "#" * level + " " + text])

        elif k == "li":
            try:
                depth = max(0, int(b.get("d") or 0))
            except Exception:
                depth = 0
            marker = f"{b.get('n') or 1}. " if b.get("o") else "- "
            text = inline(b.get("p")).strip()
            if not text:
                continue
            line = "  " * depth + marker + text
            # 连续的列表项之间只能有一个换行，否则会变成「松散列表」——
            # 每条之间多出空行，手机上看着像一堆散句
            if buf and buf[-1][0] == "li":
                buf[-1][1] = buf[-1][1] + "\n" + line
            else:
                buf.append(["li", line])

        elif k == "hr":
            buf.append(["hr", "---"])

        elif k == "p":
            text = inline(b.get("p"))
            try:
                q = int(b.get("q") or 0)
            except Exception:
                q = 0
            text = _quote(text, q).strip()
            if text:
                buf.append(["p", text])

    return "\n\n".join(t for _, t in buf).strip()
