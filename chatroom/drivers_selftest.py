"""验证 CDP 驱动：把文字打进页面、点发送、读回新增回复。

用 Chrome 跑一个"假 IDE 面板"，不需要装 Antigravity。

运行：python drivers_selftest.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from drivers import find_chrome  # noqa: E402
from drivers.cdp import CDPDriver  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DRIVERS = os.path.join(BASE_DIR, "drivers")
HTTP_PORT = 18092
CDP_PORT = 9245   # 别用 9223/9222：那是真 WorkBuddy / Antigravity 的端口
CHROME = find_chrome()


def serve() -> ThreadingHTTPServer:
    handler = partial(SimpleHTTPRequestHandler, directory=DRIVERS)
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
        f"http://127.0.0.1:{HTTP_PORT}/mock_ide.html",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_cdp(seconds: int = 20) -> None:
    """等自测自己那个 Chrome 起来。

    只判断「端口有响应」不够：端口可能被真实的 WorkBuddy 占着，
    那样测试会连着真应用往人家对话框里打字。必须确认页面里有 mock。
    """
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json", timeout=1) as r:
                targets = json.loads(r.read().decode())
            if any("mock_ide.html" in (t.get("url") or "") for t in targets):
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit(f"端口 {CDP_PORT} 上没有自测页面——是不是被别的应用占了？")


async def run() -> None:
    cfg = {
        "cdp_url": f"http://127.0.0.1:{CDP_PORT}",
        "input": "#prompt",
        "send": "#send",
        "reply": "#log",
        "settle": 0.8,
        "poll": 0.2,
        "timeout": 20,
    }
    driver = CDPDriver(cfg)
    await driver.connect()
    print("[1/14] 已连上页面")

    chunks = []
    r1 = await driver.ask("你好，介绍一下自己", on_chunk=lambda d: chunks.append(d))
    assert "Echo: 你好，介绍一下自己" in r1, r1
    assert "done" in r1, r1
    print("[2/14] 第一轮注入+读取成功：", r1.strip().replace("\n", " ")[:40])

    r2 = await driver.ask("第二轮")
    assert "Echo: 第二轮" in r2, r2
    assert "你好" not in r2, f"第二轮不该重复上一轮内容：{r2}"
    print("[3/14] 增量读取正确，只返回新回复：", r2.strip().replace("\n", " ")[:40])

    print(f"[4/14] 流式回调收到 {len(chunks)} 段")

    # 写入要兼容各种输入框。真实踩过的坑：WorkBuddy 的聊天框是
    # div[contenteditable]，老代码直接拿 HTMLInputElement 的 value setter
    # 去写，抛 Illegal invocation，报出来却是「找不到输入框」。
    await driver.eval("""(()=>{
      const add=(tag,attrs,id)=>{ if(document.getElementById(id)) return;
        const e=document.createElement(tag);
        Object.entries(attrs).forEach(([k,v])=>e.setAttribute(k,v));
        e.id=id; document.body.appendChild(e); };
      add('textarea',{},'t_area'); add('input',{},'t_input');
      add('div',{'contenteditable':'true'},'t_ce');
      return true; })()""")
    for sel in ("#t_area", "#t_input", "#t_ce"):
        st = await driver.type_text(sel, "hello")
        got = await driver.eval(driver._read_input_js(sel))
        assert st == "ok", f"{sel} 写入返回 {st}"
        assert (got or "").strip() == "hello", f"{sel} 内容不对：{got!r}"
    assert await driver.type_text("#not-here", "x") == "missing"
    print("[5/14] textarea / input / contenteditable 写入均正常，缺失时返回 missing")

    # 受控编辑器（mock 页面里那段：非可信 input 一律不理）。
    # 这是「字看得见、发送键却一直禁用、手动也发不出去」那个 bug 的回归测试：
    # 只要写 DOM 而不是走 CDP 真实输入，model 就不会更新，发送键一直是禁用态。
    cfg_ce = dict(cfg, input="#ce", send="#ce-send", reply="#ce-log")
    dce = CDPDriver(cfg_ce)
    await dce.connect()
    assert await dce.send_disabled("#ce-send") is True, "一开始发送键应该是禁用的"
    r4 = await dce.ask("受控编辑器也要能发")
    assert "Echo: 受控编辑器也要能发" in r4, r4
    print("[6/14] 受控编辑器（拒绝非可信输入）也能正常发送并读回")
    await dce.close()

    # 虚拟滚动列表：用户气泡总数恒为 1，「条数 +1」这个判据永远不成立。
    # 老代码据此判定「消息被吞」→ 重发 → 用户连收四条同样的任务。
    # 现在靠「最后一条气泡的正文」认定已送达，必须只发一次。
    cfg_v = dict(cfg, input="#v-prompt", send="#v-send", reply="#v-log",
                 user_msg="#v-user .u", send_wait=12)
    dv = CDPDriver(cfg_v)
    await dv.connect()
    rv = await dv.ask("虚拟列表也要认得出已发送")
    assert "Echo: 虚拟列表也要认得出已发送" in rv, rv
    sent = int(await dv.eval("window.__v_sent") or 0)
    assert sent == 1, f"同一条消息被发送了 {sent} 次（虚拟列表导致误判重发）"
    print("[7/14] 虚拟滚动列表只发送一次，没有误判重发")
    await dv.close()

    # 没配 reply 时退化成整页差分，也要能用
    cfg2 = {k: v for k, v in cfg.items() if k != "reply"}
    d2 = CDPDriver(cfg2)
    await d2.connect()
    r3 = await d2.ask("无回复区也能读")
    assert "Echo: 无回复区也能读" in r3, r3
    print("[8/14] 无 reply 配置时，整页差分同样可用")
    await d2.close()

    # reply 选择器会同时命中历史回复：老代码 querySelector 只读第一个节点，
    # 新回复出现后文本不变，diff 恒为空 → 死等到 timeout 返回「无输出」。
    cfg_m = dict(cfg, input="#m-prompt", send="#m-send", reply="[data-asst]", timeout=15)
    dm = CDPDriver(cfg_m)
    await dm.connect()
    rm = await dm.ask("多段回复要读到最新那条")
    assert "Echo: 多段回复要读到最新那条" in rm, f"没读到最新回复，只拿到：{rm!r}"
    print("[9/14] reply 命中多个节点时能读到最新一条")
    await dm.close()

    # 富文本回复：innerText 会把代码块、表格、链接拍平成断行的字，
    # 这里要求抽出来的东西能还原结构。
    cfg_r = dict(cfg, input="#r-prompt", send="#r-send", reply="[data-rich]", timeout=15)
    dr = CDPDriver(cfg_r)
    await dr.connect()
    rich = await dr.ask("富文本")
    assert "Echo: 富文本" in rich, f"没读到新回复：{rich!r}"

    assert dr.last_fmt == "markdown", f"应当标成 markdown，实际 {dr.last_fmt}"
    assert "```js" in rich, f"代码块围栏或语言丢了：{rich!r}"
    # 缩进必须原样保留：代码块的灵魂就是缩进
    assert "\n  if (a && b) return 1;" in rich, f"代码缩进被吃了：{rich!r}"
    assert "\n\treturn 0;" in rich, f"代码里的 Tab 被吃了：{rich!r}"
    assert "`npm test`" in rich, f"行内代码丢了：{rich!r}"
    assert "**日志**" in rich, f"加粗丢了：{rich!r}"
    assert "[文档](https://example.com/doc)" in rich, f"链接地址丢了：{rich!r}"
    assert "| 名称 | 值 |" in rich and "| a | 1 |" in rich, f"表格没还原：{rich!r}"
    assert "- 第一步" in rich and "  - 子步骤" in rich, f"嵌套列表没还原：{rich!r}"
    assert "> 注意事项" in rich, f"引用没还原：{rich!r}"
    assert "## 结论" in rich, f"标题层级没还原：{rich!r}"
    # 页面上那段是转义过的 &lt;script&gt;，对 agent 来说它就是**文字**，
    # 抽取必须原样带出来（丢掉就是篡改）。安全性由渲染层负责：
    # 渲染前先整体转义，见 client/md.js 的用例。
    assert "<script>alert(1)</script>" in rich, f"原文被改动了：{rich!r}"
    print("[10/14] 富文本抽成 markdown：代码块/表格/链接/列表/标题都在")
    await dr.close()

    # 空占位气泡：真实聊天窗收到任务后先挂一个空壳（思考中/准备中），
    # 几秒后才把字填进去。老代码把空壳也拼进结果——它只贡献一个换行符，
    # diff 就有了 1 个字符的「增长」，settle 一到就提前收工，交出去的是空白，
    # 最后落库成「(无输出)」。WorkBuddy 那句空回复就是这么来的。
    cfg_p = dict(cfg, input="#ph-prompt", send="#ph-send", reply="[data-ph]",
                 settle=0.8, timeout=25)
    dp = CDPDriver(cfg_p)
    await dp.connect()
    t0 = time.time()
    rp = await dp.ask("占位气泡也要等到真答复")
    assert "Echo: 占位气泡也要等到真答复" in rp, f"占位气泡被当成答复了：{rp!r}"
    assert time.time() - t0 >= 3.0, f"占位期就收工了（只用了 {time.time() - t0:.1f}s）"
    print("[11/14] 空占位气泡不算答复，等到真输出才算完")
    await dp.close()

    # 带字的占位壳：壳里写着「执行中」，而且真答复出来后壳还留在 DOM 里。
    # 光过滤空白挡不住它——结构化抽取会把这三个字也当成新答复。
    # skip_reply 由配置给，抓取层不猜具体文案。
    cfg_t = dict(cfg, input="#tph-prompt", send="#tph-send", reply="#tph-log",
                 skip_reply="[data-tph='true']", settle=0.8, timeout=25)
    dt = CDPDriver(cfg_t)
    await dt.connect()
    rt = await dt.ask("带字占位壳也要等到真答复")
    assert "Echo: 带字占位壳也要等到真答复" in rt, f"没读到真答复：{rt!r}"
    assert "执行中" not in rt, f"占位文字被抽进答复了：{rt!r}"
    assert dt.last_fmt == "markdown", f"应当走结构化抽取，实际 {dt.last_fmt}"
    print("[12/14] 带字的占位壳被跳过，不混进 markdown 答复")
    await dt.close()

    # 串台：上一轮回复还在往同一个节点里吐字，这时候又来一条新消息。
    # 整段 innerText 做差分看到的是「上一轮剩下的那截」，于是问 A 答 B——
    # 真机上表现为「/w 测试」等了 12 分钟，最后把上一轮的长回复当成答复。
    # 正确做法是按 DOM 位置锚定：只读最后一条用户气泡之后的助手节点。
    cfg_x = dict(cfg, input="#x-prompt", send="#x-send", reply=".x-asst",
                 user_msg=".x-user", settle=0.8, timeout=30, busy="", poll=0.2)
    dx = CDPDriver(cfg_x)
    await dx.connect()
    rx = await dx.ask("串台测试")
    assert "Echo: 串台测试" in rx, f"没拿到本次答复：{rx!r}"
    assert "旧节点被刷新" not in rx, f"上一轮的残留内容串进来了：{rx!r}"
    assert dx.last_stats.get("scoped") is True, f"没走位置锚定：{dx.last_stats}"
    print("[13/14] 上一轮还在吐字时，读到的仍是本次答复（按位置锚定，不串台）")
    await dx.close()

    # 生成中不硬发：消息会进队列，气泡立刻出现但答复要等上一轮跑完，
    # 中间任何一次读取都可能抓到上一轮的内容。先等它空下来再发。
    cfg_b = dict(cfg_x, busy="#x-stop", busy_wait=15)
    db = CDPDriver(cfg_b)
    await db.connect()
    task = asyncio.create_task(db.ask("等空闲再发"))
    await asyncio.sleep(1.2)
    assert not task.done(), "页面还在生成就抢先发出去了"
    await db.eval("(()=>{const e=document.getElementById('x-stop');"
                  "e.style.display='none';return 1})()")
    rb = await task
    assert "Echo: 等空闲再发" in rb, f"答复不对：{rb!r}"
    assert db.last_stats.get("waited_idle", 0) >= 0.5, \
        f"没等到空闲就发了：{db.last_stats}"
    print("[14/14] 生成中先等空闲再发，不把消息排进队列")
    await db.close()

    await driver.close()
    print("\n驱动验证通过。")


def main() -> None:
    if not CHROME:
        raise SystemExit("没找到 Chrome/Chromium，装一个或设 CHROME 环境变量指向可执行文件")
    httpd = serve()
    user_dir = tempfile.mkdtemp()
    chrome = launch_chrome(user_dir)
    try:
        wait_cdp()
        asyncio.run(run())
    finally:
        chrome.terminate()
        httpd.shutdown()


if __name__ == "__main__":
    main()
