"""端到端自测：起一个临时服务，模拟"我发消息 → 三个 agent 收到 → 回信 → 互相可见 → 落库"。

不联网、不动真实数据。运行：
    python selftest.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

TOKEN = "selftest-token"
PORT = 8099
BASE = f"http://127.0.0.1:{PORT}"


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-token": TOKEN},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def get(path: str) -> dict:
    req = urllib.request.Request(BASE + path, headers={"x-token": TOKEN})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def wait_ready(proc: subprocess.Popen, seconds: int = 20) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit("服务提前退出，检查上面的报错")
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.3)
    raise SystemExit("服务启动超时")


def main() -> None:
    tmp = tempfile.mkdtemp()
    cfg = {
        "token": TOKEN,
        "port": PORT,
        "base_url": BASE,
        "workdir": tmp,
        "codex_cmd": ["codex-not-installed", "exec", "{prompt}"],
        "timeout": 10,
        "auto_agents": ["codex", "workbuddy", "antigravity"],
        "require_approval": True,
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = os.path.join(tmp, "room.db")

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        wait_ready(proc)
        print("[1/6] 服务起来了")

        h = get("/api/health")
        assert len(h["agents"]) == 3, h
        print("[2/6] 三个 agent 已注册：", ", ".join(a["name"] for a in h["agents"]))

        r = post("/api/send", {"content": "帮我看看数据目录"})
        assert len(r["tasks"]) == 3, r
        print("[3/6] 一条消息分发给三个 agent，任务号：",
              ", ".join(t["assignee"] for t in r["tasks"]))

        pull = post("/api/agents/workbuddy/pull", {})
        assert pull["tasks"], pull
        assert pull["messages"], "拉取应带回我的原话"
        print("[4/6] WorkBuddy 拉到待办：", pull["tasks"][0]["prompt"][:24])
        assert len(pull["peers"]) == 2, pull["peers"]
        print("      同时看到其他成员：", ", ".join(f"{p['name']}={p['status']}" for p in pull["peers"]))

        post("/api/agents/workbuddy/status", {"status": "working", "activity": "正在读目录"})
        post("/api/agents/workbuddy/say", {"content": "目录里只有两个 csv", "task_id": pull["tasks"][0]["id"]})
        post("/api/agents/workbuddy/done", {"task_id": pull["tasks"][0]["id"], "result": "已列出 2 个文件"})
        state = get("/api/state")
        senders = [m["sender"] for m in state["messages"]]
        assert "workbuddy" in senders, senders
        print("[5/6] 回信已进房间，当前消息发送者：", sorted(set(senders)))

        blocked = post("/api/send", {"content": "rm -rf /tmp/xxx"})
        assert "blocked" in blocked, blocked
        approved = post("/api/send", {"content": "yes"})
        assert approved.get("approved"), approved
        print("[6/6] 危险指令被拦截，回复 yes 后放行：", approved["approved"])

        s = get("/api/health")["stats"]
        print("\n落库统计：", s)
        assert s["messages"] >= 6 and s["tasks"] >= 4, s
        print("全部通过。")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
