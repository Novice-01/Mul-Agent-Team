"""验证会话租约：一个身份同一时刻只允许一个活跃会话。

claim（2.6.37）管的是「结果能不能交到这条任务上」，但拦不住「这条活本来就不该
由你来领」。所以再加一层租约：pull 之前先拿票，同一身份只有一个会话能拿到。

这个自测钉住四件事：

  1. A 拿到租约之后，B pull 直接被拒（busy），而不是拿着「队列里没有」继续干；
  2. busy 的时候**一条未读都不给**——两个会话共用一个游标，谁拉了对方就看不到；
  3. A 手上握着 running 任务时，等多久 B 都进不来（判活不看 TTL）；
  4. A 一交付就让位，B 立刻能接手；老客户端（不带 session）也绕不过这道闸。

运行：python lease_selftest.py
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

PORT = 8098
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "lease-test"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# 空闲会话多久让位。测试里压到 3 秒；正式默认 4 分钟。
LEASE_TTL = 3
DB_PATH = ""


def post(path: str, payload: dict) -> tuple[int, dict]:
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


def lease_of(agent: str) -> dict:
    """直接读库，确认租约真的落在 agent_state 上（而不是只在返回值里说说）。"""
    with sqlite3.connect(DB_PATH) as c:
        row = c.execute("SELECT lease_session, lease_seen FROM agent_state WHERE id=?",
                        (agent,)).fetchone()
    return {"session": (row[0] or "") if row else "", "seen": (row[1] or 0) if row else 0}


def main() -> None:
    global DB_PATH
    tmp = tempfile.mkdtemp()
    DB_PATH = os.path.join(tmp, "room.db")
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
                          "claim_idle": 600, "stale_after": 600,
                          "lease_ttl": LEASE_TTL},
        }, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = DB_PATH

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
        print("[1/6] 服务端就绪")

        post("/api/send", {"content": "/w 以后发版要三段齐发"})
        code, a = post("/api/agents/workbuddy/pull", {"session": "A"})
        assert code == 200 and a.get("busy") is not True, a
        assert lease_of("workbuddy")["session"] == "A", lease_of("workbuddy")
        print("[2/6] 会话 A 拿到租约，库里 lease_session=A")

        # B 进来：必须被拒。关键不只是 busy 这个字段，而是**一条未读都不给**——
        # 两个会话共用一个游标，B 拉一次 A 就永远看不到那几条消息了。
        post("/api/send", {"content": "这句是给 A 的，B 不能吃掉"})
        code, b = post("/api/agents/workbuddy/pull", {"session": "B"})
        assert code == 200, code
        assert b.get("busy") is True, b
        assert b["messages"] == [] and b["tasks"] == [], b
        print("[3/6] 会话 B 被拒（busy），未读与任务一条都没给")

        code, a2 = post("/api/agents/workbuddy/pull", {"session": "A"})
        assert a2.get("busy") is not True, a2
        assert any("B 不能吃掉" in m["content"] for m in a2["messages"]), a2["messages"]
        print("[4/6] 那条消息仍在 A 手上，B 抢不走")

        # A 手里握着 running 任务：即使过了 TTL，B 也进不来（判活优先于过期）
        tid = a["tasks"][0]["id"]
        claim_a = a["tasks"][0]["claim"]
        time.sleep(LEASE_TTL + 1.5)
        code, b2 = post("/api/agents/workbuddy/pull", {"session": "B"})
        assert b2.get("busy") is True, b2
        assert (b2.get("holder") or {}).get("working") is True, b2
        # 老客户端（不带 session）同样绕不过去
        code, legacy = post("/api/agents/workbuddy/pull", {})
        assert legacy.get("busy") is True, legacy
        print("[5/6] A 手上有活时，B 与老客户端（无 session）都被挡住")

        # A 一交付就让位：B 立刻能接手，不用等 TTL
        code, _ = post("/api/agents/workbuddy/done",
                       {"task_id": tid, "claim": claim_a, "session": "A",
                        "result": "三段齐发改完了"})
        assert code == 200, code
        assert lease_of("workbuddy")["session"] == "", lease_of("workbuddy")
        code, b3 = post("/api/agents/workbuddy/pull", {"session": "B"})
        assert b3.get("busy") is not True, b3
        assert lease_of("workbuddy")["session"] == "B", lease_of("workbuddy")

        # 让出：B release 之后 A 能立刻回来；A 替 B release 则无效
        code, r = post("/api/agents/workbuddy/release", {"session": "A"})
        assert r.get("released") is False, r
        code, r = post("/api/agents/workbuddy/release", {"session": "B"})
        assert r.get("released") is True, r
        code, a3 = post("/api/agents/workbuddy/pull", {"session": "A"})
        assert a3.get("busy") is not True, a3
        print("[6/6] 交付即让位；release 只能让出自己的，别人让不动")
        print("\n会话租约自测通过。")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
