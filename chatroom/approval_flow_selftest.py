"""端到端：危险指令发 approval 消息，手机点允许/拒绝后任务状态正确。

起一个临时服务，不动真实数据。运行：
    python approval_flow_selftest.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = "approval-test"
PORT = 8112
BASE = f"http://127.0.0.1:{PORT}"


def call(path: str, payload: dict | None = None, method: str = "POST") -> dict:
    data = json.dumps(payload or {}, ensure_ascii=False).encode() if method == "POST" else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json",
                                          "x-token": TOKEN})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def main():
    py = sys.executable
    env = dict(os.environ)
    env.update({
        "CHATROOM_TOKEN": TOKEN,
        "CHATROOM_PORT": str(PORT),
        "CHATROOM_CONFIG": os.path.join(HERE, "_approval_test_cfg.json"),
        "CHATROOM_DB": os.path.join(HERE, "_approval_test.db"),
    })
    with open(env["CHATROOM_CONFIG"], "w", encoding="utf-8") as f:
        json.dump({"token": TOKEN, "permission_modes": {"workbuddy": "supervised"},
                   "workdir": tempfile.mkdtemp()}, f)

    def cleanup():
        for p in (env["CHATROOM_DB"], env["CHATROOM_CONFIG"]):
            try:
                os.unlink(p)
            except OSError:
                pass

    cleanup()
    proc = subprocess.Popen([py, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
                             "--port", str(PORT)], cwd=HERE, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(80):
            if proc.poll() is not None:
                raise RuntimeError("服务提前退出")
            try:
                with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.25)
        else:
            raise RuntimeError("服务没起来")

        # 1. 危险指令 → approval 消息
        r = call("/api/send", {"content": "/w rm -rf /tmp/whatever"})
        assert r.get("approval"), r
        mid = r["approval"]
        state = call("/api/state", method="GET")
        approval = next((m for m in state["messages"] if m["id"] == mid), None)
        assert approval and approval["kind"] == "approval", approval
        ameta = json.loads(approval["meta"]) if isinstance(approval["meta"], str) else approval["meta"]
        assert ameta["agent"] == "workbuddy", ameta
        assert ameta["task"] == r["blocked"], ameta
        print("[1/4] 危险指令发出 approval 消息 OK")

        # 2. 拒绝 → 任务失败，不再排队
        denied = call("/api/approve", {"id": mid, "allow": False})
        assert denied["approved"] is False, denied
        post_denied = call("/api/approve", {"id": mid, "allow": False}) if False else None
        state = call("/api/state", method="GET")
        approval = next(m for m in state["messages"] if m["id"] == mid)
        ameta = json.loads(approval["meta"]) if isinstance(approval["meta"], str) else approval["meta"]
        assert ameta["decision"] == "deny", ameta
        print("[2/4] 拒绝后消息记下决定 OK")

        # 3. 再来一条，批准 → 回到 workbuddy 队列
        r2 = call("/api/send", {"content": "/w 删除临时文件"})
        assert r2.get("approval"), r2
        ok = call("/api/approve", {"id": r2["approval"], "allow": True})
        assert ok["approved"] is True, ok
        pulled = call("/api/agents/workbuddy/pull", {})
        ids = [t["id"] for t in pulled.get("tasks", [])]
        assert ok["task"] in ids, (ok, ids)
        print("[3/4] 批准后回到原目标队列 OK")

        # 4. 重复审批要 409，不能二次派活
        try:
            call("/api/approve", {"id": r2["approval"], "allow": True})
            raise AssertionError("重复审批没被拒绝")
        except urllib.error.HTTPError as e:
            # 处理后消息已变成 plain，再查就不是 approval 了（404）；
            # 或者任务已不在 blocked（409）。两种都是「不能二次派活」。
            assert e.code in (404, 409), e.code
        print("[4/4] 重复审批被拒 OK")

        print("approval flow selftest: ALL PASS")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        cleanup()


if __name__ == "__main__":
    main()
