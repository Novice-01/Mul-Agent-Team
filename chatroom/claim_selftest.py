"""验证任务凭据（claim）：领任务才发凭据，交结果必须对得上。

背景（2026-12-08 真事）：任务只按人分派，同一台机器开着两个 WorkBuddy 会话，
A 领了「以后发版要三段齐发」，B 把手上「解压 project_work」的结论交了上去，
手机上就是一句答非所问的话挂在别人的问题下面。这个自测钉住三件事：

  1. 一条任务只能被一个会话领走，领的时候发 claim；
  2. 凭据不对的 say / done 一律 409，而且**不写消息**（房间里不能留脏数据）；
  3. 凭据闲置超时会退回队列，退回之后旧凭据失效（不能「复活」）。

运行：python claim_selftest.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

PORT = 8097
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "claim-test"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# 凭据闲置多久算「领了不干」。测试里压到 5 秒；正式默认 15 分钟。
CLAIM_IDLE = 5


def post(path: str, payload: dict) -> tuple[int, dict]:
    """返回 (HTTP 状态码, JSON)。409 是这条自测的重点，不能让它抛异常。"""
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-token": TOKEN},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"detail": body}


def state() -> dict:
    req = urllib.request.Request(BASE + "/api/state", headers={"x-token": TOKEN})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def messages_for(tid: str) -> list:
    return [m for m in state()["messages"] if m.get("task_id") == tid]


def wait_for(pred, timeout: float, step: float = 0.4):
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
            "session_mode": {"codex": "duplex", "workbuddy": "cooperative",
                             "antigravity": "cooperative"},
            "require_approval": False,
            "scheduler": {"enabled": True, "tick": 1, "nudge_after": 600,
                          "reassign_after": 600, "offline_after": 600,
                          "claim_idle": CLAIM_IDLE, "stale_after": 600,
                          # 租约 TTL 压得比 claim_idle 短：任务退回队列之后，
                          # 原会话手上就没活了，租约该立刻过期让位。
                          "lease_ttl": 3},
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
        else:
            raise SystemExit("服务没起来")
        print("[1/7] 服务端就绪")

        post("/api/send", {"content": "/w 以后发版要三段齐发"})
        code, d = post("/api/agents/workbuddy/pull", {"session": "A"})
        assert code == 200 and len(d["tasks"]) == 1, d
        t = d["tasks"][0]
        tid, claim_a = t["id"], t["claim"]
        assert claim_a, "pull 没发凭据"
        print(f"[2/7] 会话 A 领到任务 {tid}，凭据 {claim_a[:8]}…")

        # 同一个会话再 pull：不能把任务再发一遍，也不能换凭据
        code, d2 = post("/api/agents/workbuddy/pull", {"session": "A"})
        assert [x["id"] for x in d2["tasks"]] == [tid], d2
        assert d2["tasks"][0]["claim"] == claim_a, "同会话重取换了凭据"
        print("[3/7] 会话 A 再次 pull：拿到同一条、同一张凭据，没有多领")

        # 另一个会话：不该拿到 A 手里的任务。
        # 2.6.38 起更彻底——B 连 pull 都被租约挡住（busy），拿不到任何任务。
        code, d3 = post("/api/agents/workbuddy/pull", {"session": "B"})
        assert code == 200 and d3["tasks"] == [] and d3.get("busy") is True, d3
        print("[4/7] 会话 B pull：被租约挡住（busy），拿不到 A 手上的任务")

        # B 拿着自己编的凭据来交 A 的任务：必须 409，而且房间里一条消息都不能多
        before = len(messages_for(tid))
        code, r = post("/api/agents/workbuddy/done",
                       {"task_id": tid, "claim": "deadbeefdeadbeef",
                        "result": "解压完成，代码已经全部放到 ProjectSpace/project_work"})
        assert code == 409, (code, r)
        code2, r2 = post("/api/agents/workbuddy/say",
                         {"content": "插一句别的活", "task_id": tid,
                          "claim": "deadbeefdeadbeef"})
        assert code2 == 409, (code2, r2)
        assert len(messages_for(tid)) == before, "凭据不对却把消息写进房间了"
        with sqlite3.connect(db_path) as c:
            st, res = c.execute("SELECT status, result FROM tasks WHERE id=?", (tid,)).fetchone()
        assert st == "running" and not res, (st, res)
        print("[5/7] 凭据不对的 done / say 被拒（409），任务状态和房间内容都没变")

        # 正主持有人：说得进去、交得上去
        code, _ = post("/api/agents/workbuddy/say",
                       {"content": "开始改发版流水线", "task_id": tid, "claim": claim_a})
        assert code == 200, code
        code, _ = post("/api/agents/workbuddy/done",
                       {"task_id": tid, "claim": claim_a, "result": "三段齐发改完了"})
        assert code == 200, code
        with sqlite3.connect(db_path) as c:
            st, res = c.execute("SELECT status, result FROM tasks WHERE id=?", (tid,)).fetchone()
        assert st == "done" and res == "三段齐发改完了", (st, res)
        print("[6/7] 持凭据的会话正常说话、正常交付")

        # 领了不干：凭据闲置超时 → 退回队列，旧凭据失效
        post("/api/send", {"content": "/w 整理 docs"})
        code, d = post("/api/agents/workbuddy/pull", {"session": "A"})
        t2 = d["tasks"][0]
        assert t2["claim"], d
        released = wait_for(
            lambda: any("退回队列" in m["content"] and m["task_id"] == t2["id"]
                        for m in messages_for(t2["id"])),
            CLAIM_IDLE + 8)
        assert released, "凭据闲置没有退回队列"
        code, r = post("/api/agents/workbuddy/done",
                       {"task_id": t2["id"], "claim": t2["claim"], "result": "迟到的结果"})
        assert code == 409, (code, r)   # 墓碑生效，旧凭据不能复活
        code, d = post("/api/agents/workbuddy/pull", {"session": "B"})
        assert [x["id"] for x in d["tasks"]] == [t2["id"]], d
        code, _ = post("/api/agents/workbuddy/done",
                       {"task_id": t2["id"], "claim": d["tasks"][0]["claim"], "result": "换人做完了"})
        assert code == 200, code
        print("[7/7] 凭据闲置退回队列；旧凭据失效，新会话重新领取后能正常交付")
        print("\n任务凭据自测通过。")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
