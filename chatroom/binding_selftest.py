"""验证「会话绑定」：群成员是某个会话，不是一个应用。

三块：
  1. Codex —— 能把指定 thread id 拼进命令，上下文接到那个会话
  2. Codex 走 CDP —— 通道切过去之后不再起子进程，且面板不会替它退出重启
  3. Antigravity —— 发送前校验当前打开的对话，标题不对就中止（防止打错窗口）

运行：python binding_selftest.py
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

# 别让自测读写真实的 sessions_state.json
os.environ.setdefault("CHATROOM_STATE", os.path.join(tempfile.mkdtemp(), "sessions_state.json"))

import cdp_bind  # noqa: E402
import sessions  # noqa: E402
from drivers import find_chrome  # noqa: E402
from drivers.cdp import CDPDriver  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHROME = find_chrome()
HTTP_PORT = 18101
CDP_PORT = 9231


def test_codex_session() -> None:
    cfg = {
        "codex_cmd": ["codex", "exec", "--session", "{session}", "{prompt}"],
        "sessions": {"codex": {"id": "th_abc123", "label": "重构 data 管线"}},
        "workdir": tempfile.mkdtemp(),
    }
    s = sessions.DuplexSession("codex", cfg)
    cmd = s._build("把 csv 合并", resume=False)
    assert "th_abc123" in cmd, cmd
    assert "把 csv 合并" in cmd, cmd
    print("[1/10] Codex 命令带上了会话 id：", " ".join(cmd))

    cfg2 = dict(cfg)
    cfg2["sessions"] = {"codex": {"id": "", "label": ""}}
    s2 = sessions.DuplexSession("codex", cfg2)
    cmd2 = s2._build("hi", resume=False)
    assert "th_abc123" not in cmd2
    assert "" not in cmd2, cmd2
    print("[2/10] 没绑定会话时不留空参数：", " ".join(cmd2))


def test_resume_cmd() -> None:
    """续会话必须走 `codex exec resume`，不能是 `--continue`（后者不存在）。"""
    cfg = {
        "codex_cmd": ["codex", "exec", "{prompt}"],
        "sessions": {"codex": {"id": "th_abc123"}},
        "workdir": tempfile.mkdtemp(),
    }
    s = sessions.DuplexSession("codex", cfg)
    resumed = s._build("继续", resume=True)
    assert "resume" in resumed, resumed
    assert "--continue" not in resumed, resumed
    assert "th_abc123" in resumed, resumed
    assert "--json" in resumed, resumed
    assert resumed.index("resume") < resumed.index("继续"), resumed
    print("[3/10] 续会话用 exec resume + thread id：", " ".join(resumed))

    cfg2 = dict(cfg)
    cfg2["sessions"] = {"codex": {"id": ""}}
    s2 = sessions.DuplexSession("codex", cfg2)
    s2.thread_id = ""                     # 忽略本机记下的历史 thread
    fallback = s2._build("继续", resume=True)
    assert "--last" in fallback, fallback
    assert "--continue" not in fallback, fallback
    print("[4/10] 没有 thread id 时退回 --last：", " ".join(fallback))


def test_resume_failure_modes() -> None:
    """续会话失败分两种，处理完全不同：

    - thread 真没了（no rollout found）→ 换新会话重试，绑定作废是对的
    - 403 余额不足 / 网络错 → 跟 thread 无关，**不许**重试，更不许把绑定抹掉
    """
    tmp = tempfile.mkdtemp()
    counter = os.path.join(tmp, "n")
    fake = os.path.join(tmp, "fakecodex.py")

    def make(stderr_text: str) -> list[str]:
        """造一个「一定失败」的假 codex，返回能直接拼进 codex_cmd 的命令头。

        用 Python 脚本而不是 `#!/bin/sh` 脚本：Windows 上 create_subprocess_exec
        跑不了 shell 脚本，会报 WinError 193，这个测试就变成只在 macOS 上能过。
        """
        with open(fake, "w", encoding="utf-8") as f:
            f.write("import sys\n")
            f.write(f"open({counter!r}, 'a', encoding='utf-8').write('x')\n")
            f.write(f"sys.stderr.write({stderr_text!r} + '\\n')\n")
            f.write("sys.exit(1)\n")
        if os.path.exists(counter):
            os.remove(counter)
        return [sys.executable, fake]

    def calls() -> int:
        try:
            with open(counter, encoding="utf-8") as f:
                return len(f.read())
        except OSError:
            return 0

    base = {
        "sessions": {"codex": {"id": "th_keep"}},
        "workdir": tmp,
        "codex_json": False,
    }

    # 1) 403：不该重试，thread id 必须还在
    cfg = dict(base, codex_cmd=make("unexpected status 403 Forbidden: 预扣费额度失败") + ["exec", "{prompt}"])
    s = sessions.DuplexSession("codex", cfg)
    ok = asyncio.run(s.run("hi", None))[1]
    n = calls()
    assert not ok
    assert n == 1, f"403 竟然重试了 {n} 次"
    assert s.thread_id == "th_keep", f"绑定被抹掉了：{s.thread_id!r}"
    print(f"[5/10] 403 不重试、绑定保住（调了 {n} 次）")

    # 2) thread 失效：允许换新会话重试一次
    cfg = dict(base, codex_cmd=make("Error: no rollout found for thread th_keep") + ["exec", "{prompt}"])
    s = sessions.DuplexSession("codex", cfg)
    ok = asyncio.run(s.run("hi", None))[1]
    n = calls()
    assert not ok
    assert n == 2, f"thread 失效应该重试一次，实际 {n} 次"
    assert s.thread_id == "", f"失效后应丢弃 id，实际 {s.thread_id!r}"
    print(f"[6/10] thread 失效才重开会话（调了 {n} 次）")

    # 3) 关键词判据本身
    assert sessions._stale_thread("no rollout found")
    assert not sessions._stale_thread("403 Forbidden")
    assert not sessions._stale_thread("")
    print("[7/10] 失效判据只认 thread 相关关键词")


async def test_codex_cdp() -> None:
    """Codex 换成 CDP 通道：不走子进程，也不再让面板替它重启。"""
    base = {"workdir": tempfile.mkdtemp()}

    # 默认仍是原来的 duplex（`codex exec`），老配置改不改都能跑
    d = sessions.build("codex", base)
    assert isinstance(d, sessions.DuplexSession), f"默认通道被改了：{type(d).__name__}"

    # 切到 cdp 之后必须是 CDPSession——这是「和 WorkBuddy 一样的操作方式」的落点
    cfg_cdp = dict(base, session_mode={"codex": "cdp"},
                   drivers={"codex": {"cdp_url": "http://127.0.0.1:9224",
                                      "input": "#prompt", "send": "#send", "reply": "body"}})
    c = sessions.build("codex", cfg_cdp)
    assert isinstance(c, sessions.CDPSession), f"cdp 通道没生效：{type(c).__name__}"
    assert c.agent_id == "codex"
    print("[8/10] codex 切 cdp 后交给 CDPSession，不再起 codex exec 子进程")

    # 没有独立 .app：既不能 quit，也不能 open -a。端口没开时必须直说，
    # 而不是拿空路径去 pgrep（那样匹配到一大堆无关进程，误杀）。
    spec = cdp_bind.spec("codex")
    assert spec["launchable"] is False, "codex 不该被标成可启动"
    assert spec["app"] == "", "codex 没有独立主进程路径"
    try:
        await cdp_bind.takeover("codex", port=9299, restart=True, wait=2)
    except RuntimeError as exc:
        msg = str(exc)
        assert "不能由面板代劳重启" in msg, msg
        assert "--remote-debugging-port=9299" in msg, f"没告诉用户该怎么做：{msg}"
        print("[9/10] 端口没开时直接说清楚，不尝试退出重启：", msg[:34], "…")
    else:
        raise AssertionError("端口没开却成功了，说明它去启动了一个不存在的东西")


async def test_cdp_guard() -> None:
    driver = CDPDriver({
        "cdp_url": f"http://127.0.0.1:{CDP_PORT}",
        "input": "#prompt", "send": "#send", "reply": "#log",
        "title": "h3", "expect_title": "另一个会话",
        "settle": 0.5, "poll": 0.2, "timeout": 8,
    })
    await driver.connect()
    try:
        # 先确认真的连到了 mock 页面。否则标题读成空字符串也会「不符就中止」，
        # 测试照样绿，但校验其实一次都没生效过（Chrome 启动瞬间的 about:blank 就踩过这个坑）。
        cur = (await driver.eval(driver._read_js("h3")) or "").strip()
        assert "Mock Agent Panel" in cur, f"没连到 mock 页面，读到的是 {cur[:40]!r}"

        try:
            await driver.ask("这条不该发出去")
        except RuntimeError as exc:
            assert "不是约定的" in str(exc), exc
            assert "(空)" not in str(exc), f"标题读成空，校验形同虚设：{exc}"
            print("[10/10] 会话不符时被拦下：", str(exc)[:46])
        else:
            raise AssertionError("标题不符却没有中止，说明校验没生效")
    finally:
        await driver.close()


def main() -> None:
    test_codex_session()
    test_resume_cmd()
    test_resume_failure_modes()
    asyncio.run(test_codex_cdp())

    if not CHROME:
        raise SystemExit("没找到 Chrome/Chromium，装一个或设 CHROME 环境变量指向可执行文件")

    httpd = ThreadingHTTPServer(
        ("127.0.0.1", HTTP_PORT), partial(SimpleHTTPRequestHandler, directory=os.path.join(BASE_DIR, "drivers")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    user_dir = tempfile.mkdtemp()
    # --no-sandbox 不能省：Chrome 158 起，headless 的渲染进程在默认沙箱下
    # 跑完第一条 Runtime.evaluate 就直接断开 WS（报 ConnectionClosedError），
    # CDP 调用全废。只有自测用的这个临时实例关沙箱，不影响真实浏览器。
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
        f"--remote-debugging-port={CDP_PORT}", f"--user-data-dir={user_dir}",
        f"http://127.0.0.1:{HTTP_PORT}/mock_ide.html",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                if json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json", timeout=1).read()):
                    break
            except Exception:
                time.sleep(0.3)
        asyncio.run(test_cdp_guard())
        print("\n会话绑定验证通过。")
    finally:
        chrome.terminate()
        httpd.shutdown()


if __name__ == "__main__":
    main()
