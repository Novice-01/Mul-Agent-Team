"""验证 Antigravity 的「不重启接管」：投给它自己的本地接口，而不是杀掉重开。

要守住的几条：
  * 通道判定：配置里写着 cdp 也要改判成 hub（cdp 得杀掉重开，正好是用户不想干的事）；
  * 一键接管不重启：接口在 → 认会话 → 写配置，全程不碰应用进程；
  * 绑的会话被删了要当场改选，不能把一个不存在的 id 写进配置；
  * 派活真的能投进去、也能把回复读回来；
  * 应用没开时说人话（"把桌面版打开"），不是转圈或 500。

不碰真的 Antigravity：起一个假 hub（两个 RPC 端点），daemon 目录用
ANTIGRAVITY_DAEMON_DIR 指到临时目录，服务跑在 8096。

运行：python3 antigravity_hub_selftest.py
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "agy-hub-selftest-0123456789"
PORT = 8096
BASE = f"http://127.0.0.1:{PORT}"

A = "aaaaaaaa-1111-7000-8000-000000000001"     # 旧一点的那条
B = "bbbbbbbb-2222-7000-8000-000000000002"     # 最近在用的那条
DEAD = "cccccccc-3333-7000-8000-000000000003"  # 只有 id，会话里没有

PROMPTS: list[str] = []
STEPS: list[dict] = []
RUN = {"state": "RUN_STATE_IDLE"}
SEEN_TOKEN = {"ok": False}
ANSWER = "OK-FROM-FAKE"


class Hub(BaseHTTPRequestHandler):
    """够用的假 language_server：只实现这次要用的三个方法。"""

    def log_message(self, *a):        # 别把每个请求都打到 stderr 上
        pass

    def _json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        token = self.headers.get("x-codeium-csrf-token") or ""
        if token == "fake-csrf":
            SEEN_TOKEN["ok"] = True
        elif token != "fake-csrf":
            return self._json({"code": "unauthenticated",
                               "message": "unauthenticated: missing CSRF token"}, 401)

        if self.path.endswith("/SendUserCascadeMessage"):
            PROMPTS.append(str((body.get("items") or [{}])[0].get("text") or ""))
            STEPS.append({"type": "CORTEX_STEP_TYPE_USER_INPUT",
                          "status": "CORTEX_STEP_STATUS_DONE",
                          "userInput": {"items": [{"text": PROMPTS[-1]}]}})
            RUN["state"] = "RUN_STATE_RUNNING"
            # 真 agent 是异步回的：隔一小会儿才结束，这样轮询分支才被走到
            threading.Timer(0.7, _reply).start()
            return self._json({})

        if self.path.endswith("/GetCascadeTrajectorySteps"):
            off = max(0, int(body.get("stepOffset") or 0))
            return self._json({"steps": STEPS[off:]})

        if self.path.endswith("/ListConversations"):
            return self._json({"conversations": [
                {"id": B, "annotations": {"title": "科研"},
                 "state": {"summary": "在跑实验", "runState": RUN["state"],
                           "updateTime": "2026-12-06T05:46:59Z"}},
                {"id": A, "annotations": {"title": "旧的"},
                 "state": {"summary": "", "runState": "RUN_STATE_IDLE",
                           "updateTime": "2026-12-01T10:00:00Z"}},
            ]})

        return self._json({"code": "unimplemented",
                           "message": "unimplemented: " + self.path}, 404)


def _reply() -> None:
    STEPS.append({"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                  "status": "CORTEX_STEP_STATUS_DONE",
                  "plannerResponse": {"response": ANSWER,
                                      "messageId": "m%d" % len(STEPS)}})
    RUN["state"] = "RUN_STATE_IDLE"


def call(path: str, payload=None, method: str | None = None):
    data = None
    headers = {"x-token": TOKEN}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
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


def wait_ready(proc: subprocess.Popen, seconds: int = 30) -> None:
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


def read_cfg(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_hub(daemon_dir: str, port: int) -> str:
    os.makedirs(daemon_dir, exist_ok=True)
    path = os.path.join(daemon_dir, f"hub_{os.getpid()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "httpPort": port, "httpsPort": port + 1,
                   "lsVersion": "2.38.0", "csrfToken": "fake-csrf"}, f)
    return path


def case_targets(cfg_path: str) -> None:
    code, d = call("/api/panel/antigravity/targets")
    assert code == 200, (code, d)
    assert d["online"] is True, d
    assert d["need_restart"] is False, d
    assert [r["id"] for r in d["targets"]] == [B, A], d["targets"]
    assert d["targets"][0]["title"] == "科研", d["targets"]
    assert not any(r["current"] for r in d["targets"]), d["targets"]
    # 还没绑会话：不能硬投（投给谁都不知道），退回协作式入队，别把任务判失败
    assert d["mode"] == "cooperative", d
    print("[1/6] 接口在：列出开着的会话，标题和运行状态都对；没绑会话时不硬投")

    # 老配置里留着 cdp：界面和后端都得按接口算，不能显示「CDP 直控」
    cfg = read_cfg(cfg_path)
    cfg["session_mode"]["antigravity"] = "cdp"
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    call("/api/panel/reload", {}, "POST")
    code, d = call("/api/panel/antigravity/targets")
    assert d["mode"] == "cooperative", d      # 没会话，cdp 那条还得重开，入队最稳
    print("[2/6] 配置里残留 antigravity: cdp 且没绑会话 → 不硬投，退回队列")


def case_takeover(cfg_path: str) -> None:
    code, d = call("/api/panel/antigravity/takeover", {"id": B, "label": "科研"})
    assert code == 200, (code, d)
    assert d["thread"] == B and d["label"] == "科研", d
    assert d["mode"] == "hub" and d["need_restart"] is False, d
    texts = " / ".join(s["text"] for s in d["steps"])
    assert "没有重启" in texts, texts
    assert "重启" not in texts.replace("没有重启", ""), texts

    cfg = read_cfg(cfg_path)
    assert cfg["session_mode"]["antigravity"] == "hub", cfg["session_mode"]
    assert cfg["sessions"]["antigravity"]["id"] == B, cfg["sessions"]

    # 再点一次、不带参数：沿用已绑那条，别悄悄换人
    code, d2 = call("/api/panel/antigravity/takeover", {})
    assert code == 200 and d2["thread"] == B, d2

    # 绑上之后：通道就是接口（前提是接口在，这里一直在）
    code, t = call("/api/panel/antigravity/targets")
    assert t["mode"] == "hub", t
    print("[3/6] 一键接管：写配置 + 明确回「没有重启它」；再点一次仍沿用已绑会话")


def case_stale(cfg_path: str) -> None:
    """绑的会话被删了：当场改选，而不是把一个不存在的 id 写回去。"""
    code, d = call("/api/panel/antigravity/takeover", {"id": DEAD})
    assert code == 200, (code, d)
    assert d["thread"] == B, d
    texts = " / ".join(s["text"] for s in d["steps"])
    assert "已经不在了" in texts, texts
    assert any(s["ok"] is False for s in d["steps"]), d["steps"]
    assert read_cfg(cfg_path)["sessions"]["antigravity"]["id"] == B
    print("[4/6] 绑的会话没了 → 当场改选最近一条，并标出来")
    print("     " + texts[-60:])


def case_run(tmp: str) -> None:
    """真派一句：投进去、等它回、把回复读出来。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import sessions as S

    cfg = {
        "session_mode": {"antigravity": "hub"},
        "sessions": {"antigravity": {"id": B}},
        "timeout": 30, "agy_poll": 0.25,
    }
    sess = S.build("antigravity", cfg)
    assert isinstance(sess, S.AntigravityHubSession), type(sess)
    text, ok = asyncio.run(sess.run("帮我看下数据"))
    assert ok, text
    assert text == ANSWER, text
    assert PROMPTS[-1] == "帮我看下数据", PROMPTS
    assert SEEN_TOKEN["ok"], "请求没带 CSRF token"
    print("[5/6] 派活：消息投进同一条会话，回复读回来是「%s」" % text)


def case_offline(cfg_path: str, hub_file: str) -> None:
    """应用没开：列表照答但 online=false，接管给 400 并说「打开就行」。"""
    os.remove(hub_file)
    time.sleep(3.2)                    # hub_endpoint 有 3 秒缓存，等下过期
    code, d = call("/api/panel/antigravity/targets")
    assert code == 200, (code, d)
    assert d["online"] is False and d["targets"] == [], d
    assert "没找到" in d["detail"] or "连不上" in d["detail"], d

    code, d = call("/api/panel/antigravity/takeover", {"id": B})
    assert code == 400, (code, d)
    detail = d.get("detail") if isinstance(d, dict) else str(d)
    assert "打开" in detail, detail
    print("[6/6] 桌面版没开 → 列表为空但照答；接管 400 并提示「打开就行」")
    print("     " + str(detail)[:90])


def main() -> None:
    tmp = tempfile.mkdtemp()
    daemon_dir = os.path.join(tmp, "daemon")
    cfg_path = os.path.join(tmp, "config.json")
    hub = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    hub_file = write_hub(daemon_dir, hub.server_address[1])
    try:
        cfg = {
            "token": TOKEN,
            "port": PORT,
            "workdir": tmp,
            "timeout": 30,
            "codex_cmd": ["/bin/echo", "{prompt}"],
            "session_mode": {"codex": "duplex", "workbuddy": "cooperative",
                             "antigravity": "cooperative"},
            "sessions": {},
            "scheduler": {"enabled": False},
        }
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

        env = dict(os.environ)
        env["CHATROOM_CONFIG"] = cfg_path
        env["CHATROOM_DB"] = os.path.join(tmp, "room.db")
        env["ANTIGRAVITY_DAEMON_DIR"] = daemon_dir

        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
             "--port", str(PORT), "--log-level", "warning"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            wait_ready(proc)
            os.environ["ANTIGRAVITY_DAEMON_DIR"] = daemon_dir
            case_targets(cfg_path)
            case_takeover(cfg_path)
            case_stale(cfg_path)
            case_run(tmp)
            case_offline(cfg_path, hub_file)
            print("\nAntigravity 不重启接管验证通过。")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    finally:
        hub.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
