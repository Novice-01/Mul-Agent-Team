"""验证调度器：催办 → 超时改派。

把 nudge_after / reassign_after 调到几秒，模拟"WorkBuddy 一直不来取"的情况。

运行：python scheduler_selftest.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

PORT = 8096
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "sched-test"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-token": TOKEN},
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def messages() -> list:
    req = urllib.request.Request(BASE + "/api/state", headers={"x-token": TOKEN})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))["messages"]


def wait_for(pred, timeout: float, step: float = 0.5):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return None


def main() -> None:
    tmp = tempfile.mkdtemp()
    db_path = os.path.join(tmp, "room.db")
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({
            "token": TOKEN, "port": PORT, "workdir": tmp,
            "codex_cmd": ["codex-not-installed", "exec", "{prompt}"],
            "auto_agents": ["codex", "workbuddy", "antigravity"],
            "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cooperative"},
            "require_approval": False,
            "scheduler": {"enabled": True, "tick": 1, "nudge_after": 3,
                          "reassign_after": 7, "offline_after": 300, "fallback": "codex"},
        }, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = db_path
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BASE_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(BASE + "/api/health", timeout=1)
                break
            except Exception:
                time.sleep(0.3)
        print("[1/4] 服务端就绪")

        post("/api/send", {"content": "/w 整理一下 docs 目录"})
        print("[2/4] 已给 WorkBuddy 派活，等它来取（它不会来）")

        nudged = wait_for(lambda: any("等 workbuddy 领取" in m["content"] for m in messages()), 8)
        assert nudged, "没有产生催办消息"
        print("[3/4] 超时催办已触发：", next(m["content"] for m in messages() if "等 workbuddy 领取" in m["content"]))

        reassigned = wait_for(
            lambda: any("已改派给 codex" in m["content"] for m in messages()), 12)
        assert reassigned, "没有产生改派消息"
        print("[4/4] 超时改派已触发：", next(m["content"] for m in messages() if "已改派给 codex" in m["content"]))

        with sqlite3.connect(db_path) as c:
            rows = c.execute("SELECT assignee, status FROM tasks").fetchall()
        print("\n任务归属：", rows)
        assert any(a == "codex" for a, _ in rows), rows
        print("调度器验证通过。")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
