"""端到端自测：起一个临时服务，模拟"我发消息 → 三个 agent 收到 → 回信 → 互相可见 → 落库"，
外加三条「远控」最要紧的保证：改派后旧执行者改不动任务、任务结束能单独推一帧通知、
长消息往返一个字都不少。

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


def task_by_id(tid: str) -> dict:
    for t in get("/api/panel/tasks?limit=200")["tasks"]:
        if t["id"] == tid:
            return t
    raise AssertionError(f"任务列表里没有 {tid}")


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
        print("[1/9] 服务起来了")

        h = get("/api/state")
        assert len(h["agents"]) == 3, h
        print("[2/9] 三个 agent 已注册：", ", ".join(a["name"] for a in h["agents"]))

        r = post("/api/send", {"content": "帮我看看数据目录"})
        assert len(r["tasks"]) == 3, r
        print("[3/9] 一条消息分发给三个 agent，任务号：",
              ", ".join(t["assignee"] for t in r["tasks"]))

        pull = post("/api/agents/workbuddy/pull", {})
        assert pull["tasks"], pull
        assert pull["messages"], "拉取应带回我的原话"
        print("[4/9] WorkBuddy 拉到待办：", pull["tasks"][0]["prompt"][:24])
        assert len(pull["peers"]) == 2, pull["peers"]
        print("      同时看到其他成员：", ", ".join(f"{p['name']}={p['status']}" for p in pull["peers"]))

        post("/api/agents/workbuddy/status", {"status": "working", "activity": "正在读目录"})
        post("/api/agents/workbuddy/say", {"content": "目录里只有两个 csv", "task_id": pull["tasks"][0]["id"]})
        post("/api/agents/workbuddy/done", {"task_id": pull["tasks"][0]["id"], "result": "已列出 2 个文件"})
        state = get("/api/state")
        senders = [m["sender"] for m in state["messages"]]
        assert "workbuddy" in senders, senders
        print("[5/9] 回信已进房间，当前消息发送者：", sorted(set(senders)))

        blocked = post("/api/send", {"content": "rm -rf /tmp/xxx"})
        assert "blocked" in blocked, blocked
        approved = post("/api/send", {"content": "yes"})
        assert approved.get("approved"), approved
        print("[6/9] 危险指令被拦截，回复 yes 后放行：", approved["approved"])

        # 改派之后，原执行者手里那一份迟早会跑完并交回结果。状态不能被它改回去，
        # 否则改派方拿到的是一份属于上一个人的结论（同一件事还会被通知两次）。
        r7 = post("/api/send", {"content": "整理一下昨天的构建日志"})
        t7 = next(t for t in r7["tasks"] if t["assignee"] == "workbuddy")
        pulled7 = post("/api/agents/workbuddy/pull", {})
        assert any(t["id"] == t7["id"] for t in pulled7["tasks"]), pulled7
        post(f"/api/panel/tasks/{t7['id']}/action",
             {"action": "reassign", "to": "antigravity"})
        late = post("/api/agents/workbuddy/done",
                    {"task_id": t7["id"], "result": "旧执行者的结论"})
        assert late.get("ok") is False, late
        assert "antigravity" in (late.get("ignored") or ""), late
        after = task_by_id(t7["id"])
        assert after["status"] == "queued" and after["assignee"] == "antigravity", after
        assert "旧执行者" not in (after["result"] or ""), after
        print("[7/9] 改派后旧执行者的回执被拒：", late["ignored"])

        # 通知靠这一帧：气泡内容走 final，但协作式任务根本没有流式气泡，
        # 手机要知道「干完了/挂了」只能听 task_end。
        def scenario():
            import asyncio
            import websockets

            async def run():
                url = f"ws://127.0.0.1:{PORT}/ws?token={TOKEN}"
                async with websockets.connect(url) as ws:
                    await asyncio.wait_for(ws.recv(), timeout=5)   # bootstrap
                    await asyncio.to_thread(post, "/api/send", {"content": "跑个短任务"})
                    deadline = time.time() + 15
                    while time.time() < deadline:
                        d = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                        if d.get("type") == "task_end":
                            return d
                raise AssertionError("没等到 task_end 帧")

            return asyncio.run(run())

        end = scenario()
        assert end.get("task") and end.get("agent"), end
        assert end.get("status") in ("done", "failed"), end
        assert isinstance(end.get("seconds"), int), end
        print("[8/9] 任务结束单独推一帧：", end["agent"], end["status"],
              f'{end["seconds"]}s', (end.get("text") or "")[:18])

        # 长消息：存进去、取出来必须一字不差。
        # 展示层可以折叠（那是视觉），数据层一个字都不能少——否则「展开全文」
        # 展开出来的还是残的，而且没人会发现少了什么。
        long_text = "\n".join(f"第 {i:03d} 行 " + "日志内容" * 20 for i in range(60))
        assert len(long_text) > 3000, len(long_text)
        post("/api/send", {"content": long_text})
        got = [m for m in get("/api/state")["messages"] if m["content"] == long_text]
        assert got, "长消息没能原样取回，长度 = " + str(
            max((len(m["content"]) for m in get("/api/state")["messages"]), default=0))

        # 同一份内容走命令行摘要时会截断，但必须标明还有多少——无声截断最坏，
        # 读的人会以为它就说这么多。
        import agent_client
        shown = agent_client.format_pull({
            "messages": [{"sender": "codex", "content": long_text}],
            "tasks": [], "peers": [], "events": [],
        })
        assert long_text not in shown and "还有" in shown and "共" in shown, shown[-300:]
        print("[9/9] 长消息原样往返：", len(long_text), "字；命令行摘要标明截断")

        s = get("/api/state")["stats"]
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
