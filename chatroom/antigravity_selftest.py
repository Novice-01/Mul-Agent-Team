"""端到端验证：手机发一条 → 服务端操控"IDE 面板"→ 回复进房间。

用 Chrome 跑一个假面板代替 Antigravity，验证整条链路：
  /api/send → CDPSession → 注入 DOM → 读回复 → 落库 → 推送

运行：python antigravity_selftest.py
"""

from __future__ import annotations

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

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DRIVERS = os.path.join(BASE_DIR, "drivers")
sys.path.insert(0, BASE_DIR)
from drivers import find_chrome  # noqa: E402

CHROME = find_chrome()
HTTP_PORT = 18094
CDP_PORT = 9225
PORT = 8095
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "ag-test"


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-token": TOKEN},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def messages() -> list:
    req = urllib.request.Request(BASE + "/api/state", headers={"x-token": TOKEN})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))["messages"]


def main() -> None:
    if not CHROME:
        raise SystemExit("没找到 Chrome/Chromium，装一个或设 CHROME 环境变量指向可执行文件")

    httpd = ThreadingHTTPServer(
        ("127.0.0.1", HTTP_PORT), partial(SimpleHTTPRequestHandler, directory=DRIVERS))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    user_dir = tempfile.mkdtemp()
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
        f"--remote-debugging-port={CDP_PORT}", f"--user-data-dir={user_dir}",
        f"http://127.0.0.1:{HTTP_PORT}/mock_ide.html",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    tmp = tempfile.mkdtemp()
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({
            "token": TOKEN, "port": PORT, "workdir": tmp,
            "codex_cmd": ["codex-not-installed", "exec", "{prompt}"],
            "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cdp"},
            "require_approval": False,
            "scheduler": {"enabled": False},
            "drivers": {"antigravity": {
                "cdp_url": f"http://127.0.0.1:{CDP_PORT}",
                "input": "#prompt", "send": "#send", "reply": "#log",
                "settle": 0.8, "poll": 0.2, "timeout": 25,
            }},
        }, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = os.path.join(tmp, "room.db")
    # 这台机器上可能真跑着 Antigravity。测试要的是「没装/没开」那条路径，
    # 把接口目录指到空处，免得被自动改判成 hub 通道。
    env["ANTIGRAVITY_DAEMON_DIR"] = os.path.join(tmp, "no_daemon")
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BASE_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        # 等 chrome 真的把调试端口开起来再发：只等服务端 /health 是不够的，
        # chrome 冷启动偶尔要两秒，此时派活会落在一个还没就绪的端口上 →
        # 「没有收到 IDE 面板的回复」。这条自测以前偶发红就是它。
        deadline0 = time.time() + 20
        while time.time() < deadline0:
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=1).read()
                break
            except Exception:
                time.sleep(0.2)
        for _ in range(80):
            try:
                urllib.request.urlopen(BASE + "/api/health", timeout=1)
                break
            except Exception:
                time.sleep(0.3)
        print("[1/5] 服务端与模拟面板就绪")

        post("/api/send", {"content": "/a 你好，报一下当前进度"})
        print("[2/5] 已发送给 Antigravity（走 CDP 操控）")

        deadline = time.time() + 30
        hit = None
        while time.time() < deadline:
            hit = next((m for m in messages()
                        if m["sender"] == "antigravity" and "Echo" in (m["content"] or "")), None)
            if hit:
                break
            time.sleep(0.4)
        assert hit, "没有收到 IDE 面板的回复"
        print("[3/5] 回复已进房间：", hit["content"][:40])

        state = json.loads(urllib.request.urlopen(
            urllib.request.Request(BASE + "/api/state", headers={"x-token": TOKEN}), timeout=10).read())
        # 面板展示的通道名要用配置里的 mode（cdp），不是运行时 kind（cdp 也是
        # 服务端推，kind 仍是 duplex）。两者混用会出现「表格写双工、详情写
        # CDP 直控」的自相矛盾界面，之前就是拿这个字段排查，越查越乱。
        assert state["sessions"]["antigravity"] == "cdp", state["sessions"]
        print("[4/5] 会话模式 =", state["sessions"]["antigravity"], "（服务端直控）")

        # 4. 并发派活：第一条还在操控 IDE 时，第二条必须排队，不能并发点击。
        # 模拟点击共用输入框和一条 WebSocket，两条并发会互相打断、结果串线。
        r1 = post("/api/send", {"content": "/a 第一条并发任务"})
        r2 = post("/api/send", {"content": "/a 第二条并发任务"})
        t1, t2 = r1["tasks"][0]["id"], r2["tasks"][0]["id"]

        def task_status(tid: str) -> str:
            req = urllib.request.Request(
                BASE + "/api/panel/tasks?limit=200", headers={"x-token": TOKEN})
            with urllib.request.urlopen(req, timeout=10) as resp:
                rows = json.loads(resp.read().decode("utf-8"))["tasks"]
            return next(t["status"] for t in rows if t["id"] == tid)

        assert task_status(t1) in ("queued", "running"), task_status(t1)
        # 第二条要么还在排队，要么第一条已经极快地跑完了；但必须出现过排队提示
        texts = [m["content"] or "" for m in messages()]
        assert any("正在忙，任务已排队" in t for t in texts), texts[-10:]

        # 等两条都落地。第一条的答复必须完整（Echo + done），不能被第二条截断。
        deadline = time.time() + 40
        reply1 = None
        while time.time() < deadline:
            reply1 = next((m for m in messages()
                           if m["sender"] == "antigravity"
                           and "第一条并发任务" in (m["content"] or "")), None)
            if reply1 and "(done)" in reply1["content"] and task_status(t1) == "done":
                break
            time.sleep(0.4)
        assert reply1 and "(done)" in reply1["content"], reply1
        assert task_status(t2) in ("done", "running", "queued"), task_status(t2)
        print("[5/5] 并发派活：第二条排队，第一条回复完整（含 done）")
        print("\n整条链路验证通过。")
    finally:
        server.terminate()
        chrome.terminate()
        httpd.shutdown()
        for p in (server, chrome):
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
