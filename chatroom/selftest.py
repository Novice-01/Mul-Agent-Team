"""端到端自测：起一个临时服务，模拟"我发消息 → 三个 agent 收到 → 回信 → 互相可见 → 落库"，
外加三条「远控」最要紧的保证：改派后旧执行者改不动任务、任务结束能单独推一帧通知、
普通发言不派活、长消息、历史分页、产物上传下载、图片缩略图。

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


def meta_of(m: dict) -> dict:
    v = m.get("meta")
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            v = {}
    return v or {}


def raw_get(path: str, token: str | None = TOKEN):
    h = {"x-token": token} if token is not None else {}
    req = urllib.request.Request(BASE + path, headers=h)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read(), r.headers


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
        "require_approval": True,
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = os.path.join(tmp, "room.db")
    # 这台机器上可能真跑着 Antigravity。测试要的是「没装/没开」那条路径，
    # 把接口目录指到空处，免得被自动改判成 hub 通道。
    env["ANTIGRAVITY_DAEMON_DIR"] = os.path.join(tmp, "no_daemon")

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        wait_ready(proc)
        print("[1/13] 服务起来了")

        h = get("/api/state")
        assert len(h["agents"]) == 3, h
        print("[2/13] 三个 agent 已注册：", ", ".join(a["name"] for a in h["agents"]))

        # 普通发言只进房间，不建任务；只有 /c /w /a 才派活
        plain = post("/api/send", {"content": "大家早，今天聊两句"})
        assert plain.get("tasks") == [], plain
        assert any(m["content"] == "大家早，今天聊两句"
                   for m in get("/api/state")["messages"]), "普通发言没进房间"
        r = post("/api/send", {"content": "/w 帮我看看数据目录"})
        assert len(r["tasks"]) == 1 and r["tasks"][0]["assignee"] == "workbuddy", r
        print("[3/13] 普通发言不派活；/w 只派给 workbuddy：", r["tasks"][0]["id"])

        pull = post("/api/agents/workbuddy/pull", {})
        assert pull["tasks"], pull
        assert pull["messages"], "拉取应带回我的原话"
        print("[4/13] WorkBuddy 拉到待办：", pull["tasks"][0]["prompt"][:24])
        assert len(pull["peers"]) == 2, pull["peers"]
        print("      同时看到其他成员：", ", ".join(f"{p['name']}={p['status']}" for p in pull["peers"]))

        # 凭据是 pull 发的一次性串，交结果必须原样带回（2026-12-08 起）
        claim = pull["tasks"][0]["claim"]
        assert claim, pull
        post("/api/agents/workbuddy/status",
             {"status": "working", "activity": "正在读目录",
              "task_id": pull["tasks"][0]["id"], "claim": claim})
        post("/api/agents/workbuddy/say",
             {"content": "目录里只有两个 csv", "task_id": pull["tasks"][0]["id"], "claim": claim})
        post("/api/agents/workbuddy/done",
             {"task_id": pull["tasks"][0]["id"], "claim": claim, "result": "已列出 2 个文件"})
        state = get("/api/state")
        senders = [m["sender"] for m in state["messages"]]
        assert "workbuddy" in senders, senders
        print("[5/13] 回信已进房间，当前消息发送者：", sorted(set(senders)))

        blocked = post("/api/send", {"content": "/w rm -rf /tmp/xxx"})
        assert "blocked" in blocked, blocked
        assert task_by_id(blocked["blocked"])["assignee"] == "workbuddy", blocked
        approved = post("/api/send", {"content": "yes"})
        assert approved.get("approved"), approved
        # 批准要回到原目标的队列，不能像以前那样写死派给 codex
        assert task_by_id(approved["approved"])["assignee"] == "workbuddy", approved
        print("[6/13] 危险指令拦截后批准，仍归原目标 workbuddy：", approved["approved"])

        # 批准后的那条还排在队列里。现在一次只发一条任务，先把队列腾空，
        # 否则下面再派的那条要排到它后面，pull 一次拿不到（这正是「一个人
        # 同一时刻只盯一件事」的预期行为，不是 bug）。
        while True:
            drain = post("/api/agents/workbuddy/pull", {})
            if not drain["tasks"]:
                break
            for t in drain["tasks"]:
                post("/api/agents/workbuddy/done",
                     {"task_id": t["id"], "claim": t.get("claim"), "result": "（清队列）"})

        # 改派之后，原执行者手里那一份迟早会跑完并交回结果。状态不能被它改回去，
        # 否则改派方拿到的是一份属于上一个人的结论（同一件事还会被通知两次）。
        r7 = post("/api/send", {"content": "/w 整理一下昨天的构建日志"})
        t7 = next(t for t in r7["tasks"] if t["assignee"] == "workbuddy")
        pulled7 = post("/api/agents/workbuddy/pull", {})
        t7_pulled = next(t for t in pulled7["tasks"] if t["id"] == t7["id"])
        assert t7_pulled, pulled7
        post(f"/api/panel/tasks/{t7['id']}/action",
             {"action": "reassign", "to": "antigravity"})
        late = post("/api/agents/workbuddy/done",
                    {"task_id": t7["id"], "claim": t7_pulled["claim"],
                     "result": "旧执行者的结论"})
        assert late.get("ok") is False, late
        assert "antigravity" in (late.get("ignored") or ""), late
        after = task_by_id(t7["id"])
        assert after["status"] == "queued" and after["assignee"] == "antigravity", after
        assert "旧执行者" not in (after["result"] or ""), after
        print("[7/13] 改派后旧执行者的回执被拒：", late["ignored"])

        # 通知靠这一帧：气泡内容走 final，但协作式任务根本没有流式气泡，
        # 手机要知道「干完了/挂了」只能听 task_end。
        def scenario():
            import asyncio
            import websockets

            async def run():
                url = f"ws://127.0.0.1:{PORT}/ws?token={TOKEN}"
                async with websockets.connect(url) as ws:
                    await asyncio.wait_for(ws.recv(), timeout=5)   # bootstrap
                    await asyncio.to_thread(post, "/api/send", {"content": "/c 跑个短任务"})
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
        print("[8/13] 任务结束单独推一帧：", end["agent"], end["status"],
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
        print("[9/13] 长消息原样往返：", len(long_text), "字；命令行摘要标明截断")

        # 历史分页：游标必须是 id，不是页码——翻的时候房间还在收新消息，
        # 页码会重复/漏项。用 say 灌历史，不建任务，免得自测里起一堆进程。
        for i in range(70):
            post("/api/agents/workbuddy/say", {"content": f"历史第 {i:02d} 条"})
        latest = get("/api/state")["messages"]
        assert len(latest) == 60, len(latest)
        seen = {m["id"] for m in latest}
        cursor = latest[0]["id"]
        pages, has_more = 0, True
        while has_more and pages < 20:
            d = get(f"/api/messages?before={cursor}&limit=20")
            batch = d["messages"]
            assert batch, "has_more 说还有，却没给消息"
            ids = [m["id"] for m in batch]
            assert ids == sorted(ids), ids
            assert all(i < cursor for i in ids), (ids, cursor)
            assert not (set(ids) & seen), "分页重复给了消息"
            seen.update(ids)
            cursor = d["oldest"]
            has_more = d["has_more"]
            pages += 1
        assert not has_more and pages > 1, (pages, has_more)
        assert len(seen) >= 70, len(seen)
        # 参数要能收住，别让客户端一次把整库拉走
        assert len(get("/api/messages?limit=999")["messages"]) <= 100
        print("[10/13] 历史分页：", pages, "页无重无漏，共见过", len(seen), "条")

        # 产物：文件本体不进 WS 帧，走带鉴权的独立下载接口
        import base64
        payload = ("构建报告\n" * 40).encode("utf-8")
        up = post("/api/artifacts", {
            "name": "../../../报告.txt",       # 路径必须被剥掉，不让碰文件系统
            "content": base64.b64encode(payload).decode("ascii"),
            "agent": "workbuddy", "task_id": t7["id"],
        })
        art = up["artifact"]
        assert art["name"] == "报告.txt" and art["size"] == len(payload), art
        assert art["kind"] == "upload" and art["agent_id"] == "workbuddy", art
        assert any(m["kind"] == "artifact" and
                   (meta_of(m).get("artifact") or {}).get("id") == art["id"]
                   for m in get("/api/state")["messages"]), "产物消息没进房间"

        body, heads = raw_get(f"/api/artifacts/{art['id']}")
        assert body == payload, (len(body), len(payload))
        assert "attachment" in heads.get("Content-Disposition", ""), dict(heads)
        body2, _ = raw_get(f"/api/artifacts/{art['id']}?inline=1")
        assert body2 == payload
        try:
            raw_get(f"/api/artifacts/{art['id']}", token="wrong")
            raise AssertionError("没带口令也能下载产物")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401, exc.code

        try:
            post("/api/artifacts", {"name": "x.txt", "content": "不是 base64!!"})
            raise AssertionError("非法 base64 被接受了")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400, exc.code

        req = urllib.request.Request(BASE + f"/api/artifacts/{art['id']}",
                                     method="DELETE", headers={"x-token": TOKEN})
        with urllib.request.urlopen(req, timeout=15) as r:
            assert r.status == 200
        try:
            raw_get(f"/api/artifacts/{art['id']}")
            raise AssertionError("删除后还能下载")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404, exc.code
        print("[11/13] 产物上传/鉴权下载/删除都通；文件名路径已剥掉")

        # 图片：没有扩展名也要靠魔数认出来；缩略图按 id 缓存、返回 JPEG
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4"
            "nGO8o2HDgA0wYRUdtBIA/ygBUI2ZtV0AAAAASUVORK5CYII=")
        img = post("/api/artifacts", {
            "name": "screenshot_no_ext", "content": base64.b64encode(png).decode("ascii"),
            "agent": "codex",
        })["artifact"]
        assert img["mime"] == "image/png", img
        thumb, th = raw_get(f"/api/artifacts/{img['id']}/thumb")
        assert th.get("Content-Type", "").startswith("image/jpeg"), dict(th)
        assert thumb[:2] == b"\xff\xd8", thumb[:8]
        thumb2, _ = raw_get(f"/api/artifacts/{img['id']}/thumb")
        assert thumb2 == thumb, "缩略图缓存不稳定"
        body3, _ = raw_get(f"/api/artifacts/{img['id']}?inline=1")
        assert body3 == png
        print("[12/13] 图片靠魔数识别；缩略图返回 JPEG 且缓存稳定")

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
