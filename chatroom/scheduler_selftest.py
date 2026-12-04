"""验证调度器：催办 → 超时改派 → 领走后不回音判负。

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
            "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cooperative"},
            "require_approval": False,
            "scheduler": {"enabled": True, "tick": 1, "nudge_after": 3,
                          "reassign_after": 7, "offline_after": 300, "fallback": "codex",
                          # 领走之后没人回音：正常是 30 分钟，测试里压到 3 秒
                          "stale_after": 3},
        }, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = db_path

    def spawn():
        return subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
             "--port", str(PORT), "--log-level", "warning"],
            cwd=BASE_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )

    def wait_ready() -> None:
        for _ in range(60):
            try:
                urllib.request.urlopen(BASE + "/api/health", timeout=1)
                return
            except Exception:
                time.sleep(0.3)
        raise SystemExit("服务没起来")

    proc = spawn()
    try:
        wait_ready()
        print("[1/6] 服务端就绪")

        post("/api/send", {"content": "/w 整理一下 docs 目录"})
        print("[2/6] 已给 WorkBuddy 派活，等它来取（它不会来）")

        nudged = wait_for(lambda: any("等 workbuddy 领取" in m["content"] for m in messages()), 8)
        assert nudged, "没有产生催办消息"
        print("[3/6] 超时催办已触发：", next(m["content"] for m in messages() if "等 workbuddy 领取" in m["content"]))

        reassigned = wait_for(
            lambda: any("已改派给 codex" in m["content"] for m in messages()), 12)
        assert reassigned, "没有产生改派消息"
        print("[4/6] 超时改派已触发：", next(m["content"] for m in messages() if "已改派给 codex" in m["content"]))

        # 领走 ≠ 干完。协作式 agent 崩了/被关了，状态会永远停在 running，
        # 改派只看 queued 救不了它——没有这道兜底，手机上看到的就是「一直在跑」。
        r5 = post("/api/send", {"content": "/a 查一下昨天的日志"})
        t5 = next(t for t in r5["tasks"] if t["assignee"] == "antigravity")
        post("/api/agents/antigravity/pull", {})
        stale = wait_for(
            lambda: any("没有回音" in m["content"] and m["task_id"] == t5["id"]
                        for m in messages()), 15)
        assert stale, "领走后一直不回音，没有被判负"
        with sqlite3.connect(db_path) as c:
            st5 = c.execute("SELECT status, error FROM tasks WHERE id=?", (t5["id"],)).fetchone()
        assert st5 and st5[0] == "failed" and "没有回音" in (st5[1] or ""), st5
        print("[5/6] 领走后不回音被判负：", next(m["content"] for m in messages()
                                          if m["task_id"] == t5["id"] and "没有回音" in m["content"]))

        # 进程被杀 = 正在跑的活没有主人了。以前只能等 stale_after（默认 30 分钟）
        # 兜底，这半小时里手机上是「执行中」，用户分不清是还在跑还是早死了。
        # 重启时应当当场算清，并且把派活时插的那条空流式占位补上说明。
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        orphan = "t-orphan-restart"
        with sqlite3.connect(db_path) as c:
            c.execute("INSERT INTO tasks(id,ts,prompt,status,assignee,updated)"
                      " VALUES(?,?,?,?,?,?)",
                      (orphan, time.time(), "写一份周报", "running", "workbuddy", time.time()))
            c.execute("INSERT INTO messages(ts,sender,kind,content,task_id,meta,fmt)"
                      " VALUES(?,?,?,?,?,?,?)",
                      (time.time(), "workbuddy", "agent", "", orphan,
                       json.dumps({"stream": True}), "plain"))
        proc = spawn()
        wait_ready()
        with sqlite3.connect(db_path) as c:
            c.row_factory = sqlite3.Row
            st = c.execute("SELECT status,error FROM tasks WHERE id=?", (orphan,)).fetchone()
            mc = c.execute("SELECT content FROM messages WHERE task_id=?", (orphan,)).fetchone()
        assert st["status"] == "failed" and "重启" in (st["error"] or ""), dict(st)
        assert "中断" in (mc["content"] or ""), mc["content"]
        print("[6/6] 重启时把上次没跑完的任务当场判负，空的流式占位补上「这条回复中断了」")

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
