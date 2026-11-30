"""验证「会话绑定」：群成员是某个会话，不是一个应用。

两块：
  1. Codex —— 能把指定 thread id 拼进命令，上下文接到那个会话
  2. Antigravity —— 发送前校验当前打开的对话，标题不对就中止（防止打错窗口）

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
    print("[1/3] Codex 命令带上了会话 id：", " ".join(cmd))

    cfg2 = dict(cfg)
    cfg2["sessions"] = {"codex": {"id": "", "label": ""}}
    s2 = sessions.DuplexSession("codex", cfg2)
    cmd2 = s2._build("hi", resume=False)
    assert "th_abc123" not in cmd2
    assert "" not in cmd2, cmd2
    print("[2/4] 没绑定会话时不留空参数：", " ".join(cmd2))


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
    print("[3/4] 续会话用 exec resume + thread id：", " ".join(resumed))

    cfg2 = dict(cfg)
    cfg2["sessions"] = {"codex": {"id": ""}}
    s2 = sessions.DuplexSession("codex", cfg2)
    s2.thread_id = ""                     # 忽略本机记下的历史 thread
    fallback = s2._build("继续", resume=True)
    assert "--last" in fallback, fallback
    assert "--continue" not in fallback, fallback
    print("[4/4] 没有 thread id 时退回 --last：", " ".join(fallback))


async def test_cdp_guard() -> None:
    driver = CDPDriver({
        "cdp_url": f"http://127.0.0.1:{CDP_PORT}",
        "input": "#prompt", "send": "#send", "reply": "#log",
        "title": "h3", "expect_title": "另一个会话",
        "settle": 0.5, "poll": 0.2, "timeout": 8,
    })
    await driver.connect()
    try:
        try:
            await driver.ask("这条不该发出去")
        except RuntimeError as exc:
            assert "不是约定的" in str(exc), exc
            print("[3/3] 会话不符时被拦下：", str(exc)[:46])
        else:
            raise AssertionError("标题不符却没有中止，说明校验没生效")
    finally:
        await driver.close()


def main() -> None:
    test_codex_session()
    test_resume_cmd()

    if not CHROME:
        raise SystemExit("没找到 Chrome/Chromium，装一个或设 CHROME 环境变量指向可执行文件")

    httpd = ThreadingHTTPServer(
        ("127.0.0.1", HTTP_PORT), partial(SimpleHTTPRequestHandler, directory=os.path.join(BASE_DIR, "drivers")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    user_dir = tempfile.mkdtemp()
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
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
