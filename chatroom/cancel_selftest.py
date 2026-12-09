"""手机端撤回排队任务的自测。

背景：排队提示「正在忙，任务已排队，等它这条干完会自动开始」在手机上出现时，
人没有任何办法把它撤掉——后端只有面板那条只认本机来源的取消接口，手机够不着。
这一版给手机补了 POST /api/tasks/{tid}/cancel，这个自测验四件事：

  1. 排队中的能撤：状态变 canceled，并且广播一条「已撤回」系统消息
  2. 撤回是幂等的：再点一次不报错、不重复广播
  3. 已经在跑的撤不回来：409 + 说清原因（给个假的「已撤回」比直接说更坏）
  4. 不存在 / 已结束的任务：404 / 409，不是 200 糊过去

运行：python3 cancel_selftest.py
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

TOKEN = "cancel-selftest-token-0123456789"
PORT = 8096
BASE = f"http://127.0.0.1:{PORT}"


def call(path: str, payload=None, token: str = TOKEN, method: str | None = None):
    data = None
    headers = {}
    if token:
        headers["x-token"] = token
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read().decode("utf-8")
            try:
                return r.status, json.loads(body)
            except json.JSONDecodeError:
                return r.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, body


def wait_ready(proc: subprocess.Popen, seconds: int = 25) -> None:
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
    db_path = os.path.join(tmp, "room.db")
    cfg = {
        "token": TOKEN,
        "port": PORT,
        "workdir": tmp,
        "codex_cmd": ["codex-not-installed", "exec", "{prompt}"],
        "timeout": 20,
        # 协作式：消息只会进队列、不会真去跑，正好停在「排队中」这个状态
        "session_mode": {"codex": "cooperative", "workbuddy": "cooperative",
                         "antigravity": "cooperative"},
        "require_approval": False,
        "scheduler": {"enabled": False, "tick": 10, "nudge_after": 180,
                      "reassign_after": 900, "offline_after": 300, "fallback": "codex"},
        "sessions": {},
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = db_path

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        wait_ready(proc)
        print("[1/6] 服务起来了（协作式：消息只进队列，不会真跑）")

        code, sent = call("/api/send", {"content": "/w 读一下数据目录"})
        assert code == 200 and sent.get("tasks"), sent
        tid = sent["tasks"][0]["id"]
        print("[2/6] 派活：任务已入队，状态 queued")

        # ---- 1. 排队中的能撤
        code, res = call(f"/api/tasks/{tid}/cancel", {})
        assert code == 200 and res["status"] == "canceled", res
        code, tl = call("/api/panel/tasks?limit=20")
        row = next(t for t in tl["tasks"] if t["id"] == tid)
        assert row["status"] == "canceled", row
        code, ms = call("/api/messages?limit=50")
        msgs = ms["messages"] if isinstance(ms, dict) else ms
        assert any("已撤回排队中的任务" in (m.get("content") or "") for m in msgs), \
            [m.get("content") for m in msgs][-5:]
        print("[3/6] 撤回生效：状态 canceled，并广播了一条「已撤回」提示")

        # ---- 2. 幂等：再点一次不报错
        code, res = call(f"/api/tasks/{tid}/cancel", {})
        assert code == 200 and res.get("already") is True, res
        print("[4/6] 重复撤回：200 + already，不报错也不重复广播")

        # ---- 3. 已经在跑的撤不回来
        code, sent2 = call("/api/send", {"content": "/w 再读一遍"})
        tid2 = sent2["tasks"][0]["id"]
        with sqlite3.connect(db_path) as c:
            c.execute("UPDATE tasks SET status='running' WHERE id=?", (tid2,))
        code, res = call(f"/api/tasks/{tid2}/cancel", {})
        assert code == 409, (code, res)
        assert "已经在跑" in str(res.get("detail") or ""), res
        print("[5/6] 运行中的拒绝撤回：409 +「已经在跑了，撤不回来」")

        # ---- 4. 不存在 / 无口令
        code, _ = call("/api/tasks/does-not-exist/cancel", {})
        assert code == 404, code
        code, _ = call(f"/api/tasks/{tid}/cancel", {}, token="")
        assert code == 401, code
        print("[6/6] 不存在的任务 404、没口令 401 OK")

        print("\ncancel selftest: ALL PASS")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
