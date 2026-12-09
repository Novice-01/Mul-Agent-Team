"""验证 Antigravity 的长回复不会被交成半截。

背景（12-10 00:30 那几条）：手机上看到的答复断在
    「测试窗口 MAE 直接从 `2.1」
反引号都没闭合。查库发现落库就只有 144 字——不是手机渲染截的，是服务端
早收工了。两个原因叠在一起：

  1. 正文只留最后一个 PLANNER_RESPONSE（`answer = txt` 覆盖）。一轮回复被
     拆成「先讲结论 → 调工具 → 再补一段」时，前面那段整段丢掉。
  2. 收工判据是 `state != RUNNING`，看到一次 IDLE 就返回。Antigravity 在
     换段、转去调工具时会闪一下 IDLE/WAITING，那一刻正文正好写到一半。

这份自测用一个假 hub 精确复现这两条：
  1. 一步里正文从半截长成完整 → 不能把半截和完整叠成两遍
  2. 中途闪一次 IDLE（不到 settle 就回到 RUNNING）→ 不许收工
  3. 第二步补一段 → 两段都要在，且按步序拼
  4. 真的停下来之后 → 正常收工，别把 settle 拖成 timeout

运行：python3 antigravity_partial_selftest.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sessions

CID = "aaaaaaaa-1111-7000-8000-00000000000a"

PART1_HALF = "对，完全可以彻底定下来不动了！\n- 单独加到标准基线上，测试窗口 MAE 直接从 `2.1"
PART1_FULL = "对，完全可以彻底定下来不动了！\n- 单独加到标准基线上，测试窗口 MAE 直接从 `2.1` 降到 `1.4`"
PART2 = "降幅约 33%，三个随机种子结论一致。"

STEPS: list[dict] = []
RUN = {"state": "RUN_STATE_IDLE"}
SENT: list[str] = []


def _planner(text: str, status: str = "CORTEX_STEP_STATUS_DONE") -> dict:
    return {"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "status": status,
            "plannerResponse": {"response": text}}


class Hub(BaseHTTPRequestHandler):
    def log_message(self, *a):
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
        if (self.headers.get("x-codeium-csrf-token") or "") != "fake-csrf":
            return self._json({"code": "unauthenticated",
                               "message": "unauthenticated: missing CSRF token"}, 401)

        if self.path.endswith("/SendUserCascadeMessage"):
            SENT.append(str((body.get("items") or [{}])[0].get("text") or ""))
            STEPS.append({"type": "CORTEX_STEP_TYPE_USER_INPUT",
                          "status": "CORTEX_STEP_STATUS_DONE",
                          "userInput": {"items": [{"text": SENT[-1]}]}})
            RUN["state"] = "RUN_STATE_RUNNING"
            threading.Thread(target=_timeline, daemon=True).start()
            return self._json({})

        if self.path.endswith("/GetCascadeTrajectorySteps"):
            off = max(0, int(body.get("stepOffset") or 0))
            return self._json({"steps": STEPS[off:]})

        if self.path.endswith("/ListConversations"):
            return self._json({"conversations": [
                {"id": CID, "annotations": {"title": "自测会话"},
                 "state": {"runState": RUN["state"]}}]})

        return self._json({"code": "unimplemented",
                           "message": "unimplemented: " + self.path}, 404)


def _timeline() -> None:
    """按「真实 agent 的节奏」推进：先吐半截、闪一下 IDLE、补全、再补一段。"""
    time.sleep(0.05)
    STEPS.append(_planner(PART1_HALF, "CORTEX_STEP_STATUS_RUNNING"))
    time.sleep(0.07)
    RUN["state"] = "RUN_STATE_IDLE"          # ← 换段瞬间的那一下
    time.sleep(0.10)                          #   不到 settle，不该收工
    RUN["state"] = "RUN_STATE_RUNNING"
    time.sleep(0.04)
    STEPS[1]["plannerResponse"]["response"] = PART1_FULL   # 同一步变长
    time.sleep(0.04)
    STEPS.append(_planner(PART2))            # 第二步：补一段
    time.sleep(0.06)
    RUN["state"] = "RUN_STATE_IDLE"          # 这次是真结束


def write_hub(port: int) -> str:
    d = tempfile.mkdtemp(prefix="agy-partial-")
    path = os.path.join(d, f"hub_{os.getpid()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "httpPort": port, "httpsPort": port + 1,
                   "lsVersion": "2.38.0", "csrfToken": "fake-csrf"}, f)
    return d


def run_once() -> tuple[str, bool, float]:
    STEPS.clear()
    SENT.clear()
    RUN["state"] = "RUN_STATE_IDLE"
    cfg = {"sessions": {"antigravity": {"id": CID}},
           "agy_poll": 0.04, "agy_settle": 0.25, "timeout": 6}
    sess = sessions.AntigravityHubSession("antigravity", cfg)

    async def on_chunk(_t):
        return None

    t0 = time.time()
    text, ok = asyncio.run(sess.run("流型辅助能不能定下来", on_chunk, None))
    return text, ok, time.time() - t0


def main() -> None:
    port = 8124
    daemon_dir = write_hub(port)
    os.environ["ANTIGRAVITY_DAEMON_DIR"] = daemon_dir
    sessions.HUB_DIR = daemon_dir
    sessions._HUB_CACHE[0], sessions._HUB_CACHE[1] = 0.0, None

    srv = ThreadingHTTPServer(("127.0.0.1", port), Hub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        text, ok, secs = run_once()
        assert ok, text
        # 1. 正文不能因为「同一步变长」被叠成两遍
        assert text.count("完全可以彻底定下来") == 1, text
        # 2. 半截版本不能成为最终结果
        assert "`2.1` 降到 `1.4`" in text, text
        # 3. 第二步那段也要在，且排在后面
        assert PART2 in text, text
        assert text.find("定下来") < text.find("降幅"), text
        # 4. 闪 IDLE 那一下没收工：真收工的话第二步根本没机会出现
        print("[1/3] 半截 → 完整：不叠两遍，也不停在 `2.1")

        assert "直接从 `2.1\n" not in text and not text.endswith("`2.1"), text
        print("[2/3] 中途闪 IDLE 没被当成结束，补的第二段也在")

        # 5. settle 只该多等一小会儿，不能把 timeout 拖满
        assert secs < 3.0, f"收工太慢：{secs:.1f}s（settle=0.25、timeout=6）"
        print(f"[3/3] 真结束之后正常收工（{secs:.2f}s，没拖到 timeout）OK")

        print("\nantigravity_partial selftest: ALL PASS")
    finally:
        srv.shutdown()
        os.environ.pop("ANTIGRAVITY_DAEMON_DIR", None)
        sessions._HUB_CACHE[0], sessions._HUB_CACHE[1] = 0.0, None


if __name__ == "__main__":
    main()
