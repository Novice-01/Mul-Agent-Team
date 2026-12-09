"""验证 Antigravity 通道也能把「它要你选」送到手机上。

背景：hub 通道原来只认 PLANNER_RESPONSE，Antigravity 一旦停下来等用户回答，
服务端就一路等到 timeout，手机上只看到「执行中」然后半截话。真实的等待态是
轨迹里一条 `CORTEX_STEP_TYPE_ASK_QUESTION` + `CORTEX_STEP_STATUS_WAITING`，
答案要用 HandleCascadeUserInteraction 回写（轨迹 id + 步序号 + askQuestion）。

这份自测用一个假 hub 跑真的 AntigravityHubSession，四条路各走一遍：
  1. 单选：题面/选项/描述送到 on_prompt，答案按 option id 回写，之后读到正文
  2. 多选 + 自定义：两个 id 与 writeInResponse 一起回
  3. 跳过：skipped=true，不硬选一个
  4. 审批（permission）：允许 → allow=true + PERMISSION_SCOPE_ONCE

运行：python3 ask_hub_selftest.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sessions

CID = "dddddddd-4444-7000-8000-000000000004"
TRAJ = "eeeeeeee-5555-7000-8000-000000000005"
ANSWER = "好，那就按这个来。"

# 假 hub 的共享状态
STEPS: list[dict] = []
RUN = {"state": "RUN_STATE_IDLE"}
SENT: list[str] = []
INTERACTIONS: list[dict] = []
PENDING_ASK: dict = {}          # 下一次 SendUserCascadeMessage 之后要挂上的等待步
PENDING_STEP: dict = {}         # 直接挂一条现成的等待步（审批用）


def _ask_step(questions: list[dict], index: int) -> dict:
    return {"type": "CORTEX_STEP_TYPE_ASK_QUESTION",
            "status": "CORTEX_STEP_STATUS_WAITING",
            "askQuestion": {"questions": questions},
            "metadata": {"sourceTrajectoryStepInfo": {"trajectoryId": TRAJ,
                                                     "stepIndex": index,
                                                     "cascadeId": CID}}}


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
            if PENDING_STEP.get("step"):
                STEPS.append(PENDING_STEP.pop("step"))
            elif PENDING_ASK.get("questions"):
                # 真 agent 是「跑一会儿才开口问」：隔一下再挂等待步，轮询分支才会走到
                threading.Timer(0.25, _hang_ask).start()
            else:
                threading.Timer(0.25, _finish).start()
            return self._json({})

        if self.path.endswith("/GetCascadeTrajectorySteps"):
            off = max(0, int(body.get("stepOffset") or 0))
            return self._json({"steps": STEPS[off:]})

        if self.path.endswith("/ListConversations"):
            return self._json({"conversations": [
                {"id": CID, "annotations": {"title": "自测会话"},
                 "state": {"runState": RUN["state"]}}]})

        if self.path.endswith("/HandleCascadeUserInteraction"):
            INTERACTIONS.append(body)
            inter = body.get("interaction") or {}
            idx = int(inter.get("stepIndex") or 0)
            field = None
            for k in ("askQuestion", "permission", "runCommand"):
                if k in inter:
                    field = k
            if 0 <= idx < len(STEPS) and field:
                step = STEPS[idx]
                step["status"] = "CORTEX_STEP_STATUS_DONE"
                step.setdefault("completedInteractions", []).append(
                    {"request": {}, "response": inter})
            threading.Timer(0.2, _finish).start()
            return self._json({})

        return self._json({"code": "unimplemented",
                           "message": "unimplemented: " + self.path}, 404)


def _hang_ask() -> None:
    questions = PENDING_ASK.get("questions") or []
    idx = len(STEPS)
    STEPS.append(_ask_step(questions, idx))
    # 让「步内序号」和「列表下标」一致，断言才能直接比
    STEPS[idx]["metadata"]["sourceTrajectoryStepInfo"]["stepIndex"] = idx
    RUN["state"] = "RUN_STATE_RUNNING"


def _finish() -> None:
    STEPS.append({"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                  "status": "CORTEX_STEP_STATUS_DONE",
                  "plannerResponse": {"response": ANSWER}})
    RUN["state"] = "RUN_STATE_IDLE"


def write_hub(port: int) -> str:
    d = tempfile.mkdtemp(prefix="agy-ask-")
    path = os.path.join(d, f"hub_{os.getpid()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "httpPort": port, "httpsPort": port + 1,
                   "lsVersion": "2.38.0", "csrfToken": "fake-csrf"}, f)
    return d


def run_once(questions: list[dict], answer_for) -> tuple[str, bool, list]:
    """跑一轮：挂上设定的等待步，用 answer_for(question, options, spec) 作答。"""
    STEPS.clear()
    SENT.clear()
    INTERACTIONS.clear()
    PENDING_ASK["questions"] = questions
    RUN["state"] = "RUN_STATE_IDLE"

    cfg = {"sessions": {"antigravity": {"id": CID}}, "agy_poll": 0.05, "timeout": 8}
    sess = sessions.AntigravityHubSession("antigravity", cfg)
    prompts: list = []

    async def on_chunk(_t):
        return None

    async def on_prompt(question, options, spec):
        prompts.append((question, options, spec))
        return answer_for(len(prompts) - 1)

    text, ok = asyncio.run(sess.run("测试一下", on_chunk, on_prompt))
    return text, ok, prompts


def main() -> None:
    port = 8123
    daemon_dir = write_hub(port)
    # HUB_DIR 是 import 时按环境变量算好的，改 env 没用，直接换目录
    os.environ["ANTIGRAVITY_DAEMON_DIR"] = daemon_dir
    sessions.HUB_DIR = daemon_dir
    sessions._HUB_CACHE[0], sessions._HUB_CACHE[1] = 0.0, None

    srv = ThreadingHTTPServer(("127.0.0.1", port), Hub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # ---- 1. 单选 ----
        text, ok, prompts = run_once(
            [{"question": "选 A 还是 B？", "isMultiSelect": False,
              "options": [{"id": "1", "text": "A 方案"}, {"id": "2", "text": "B 方案"}]}],
            lambda i: {"choices": [1]})
        assert ok, text
        assert text == ANSWER, text
        assert prompts, "没把题面送到手机上"
        q, options, spec = prompts[0]
        assert q == "选 A 还是 B？", q
        assert options == ["A 方案", "B 方案"], options
        assert spec["multiSelect"] is False and spec["dismissible"] is True, spec
        inter = INTERACTIONS[0]["interaction"]
        assert inter["trajectoryId"] == TRAJ, inter
        assert inter["stepIndex"] == 1, inter
        resp = inter["askQuestion"]["responses"][0]
        assert resp["question"] == "选 A 还是 B？", resp
        assert resp["selectedOptionIds"] == ["2"], resp       # 回的是 id，不是下标
        assert resp["skipped"] is False, resp
        assert "writeInResponse" not in resp, resp
        print("[1/5] 单选：题面/选项送到手机，答案按 option id 回写，之后读到正文 OK")

        # ---- 2. 多选 + 自定义 ----
        text, ok, prompts = run_once(
            [{"question": "本周做哪几件？", "isMultiSelect": True,
              "options": [{"id": "1", "text": "写论文"}, {"id": "2", "text": "跑实验"},
                          {"id": "3", "text": "改代码"}]}],
            lambda i: {"choices": [0, 2], "custom": "顺手整理日志"})
        assert ok and text == ANSWER, text
        assert prompts[0][2]["multiSelect"] is True, prompts[0][2]
        resp = INTERACTIONS[0]["interaction"]["askQuestion"]["responses"][0]
        assert resp["selectedOptionIds"] == ["1", "3"], resp
        assert resp["writeInResponse"] == "顺手整理日志", resp
        print("[2/5] 多选 + 自定义答案：两个 id 与 writeInResponse 一起回 OK")

        # ---- 3. 跳过 ----
        text, ok, prompts = run_once(
            [{"question": "要不要继续？", "isMultiSelect": False,
              "options": [{"id": "1", "text": "继续"}, {"id": "2", "text": "停"}]}],
            lambda i: {"dismiss": True})
        assert ok and text == ANSWER, text
        resp = INTERACTIONS[0]["interaction"]["askQuestion"]["responses"][0]
        assert resp["skipped"] is True and resp["selectedOptionIds"] == [], resp
        print("[3/5] 跳过：skipped=true、不硬塞一个选项 OK")

        # ---- 4. 多问：一次回写两条 ----
        text, ok, prompts = run_once(
            [{"question": "第一题？", "options": [{"id": "1", "text": "X"}]},
             {"question": "第二题？", "options": [{"id": "1", "text": "Y"}]}],
            lambda i: {"choices": [0]})
        assert ok, text
        assert len(prompts) == 2, prompts        # 两题都要问人，不能只答第一题
        resps = INTERACTIONS[0]["interaction"]["askQuestion"]["responses"]
        assert [r["question"] for r in resps] == ["第一题？", "第二题？"], resps
        print("[4/5] 一次多问：逐题问完，再一次性回写两题 OK")

        # ---- 5. 审批 ----
        STEPS.clear(); SENT.clear(); INTERACTIONS.clear()
        PENDING_ASK["questions"] = []
        PENDING_STEP["step"] = {
            "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
            "status": "CORTEX_STEP_STATUS_WAITING",
            "requestedInteraction": {"permission": {
                "actionDescription": "运行命令：rm -rf /tmp/x",
                "reason": "清理临时目录"}},
            "metadata": {"sourceTrajectoryStepInfo": {
                "trajectoryId": TRAJ, "stepIndex": 0, "cascadeId": CID}},
        }
        RUN["state"] = "RUN_STATE_IDLE"
        cfg = {"sessions": {"antigravity": {"id": CID}}, "agy_poll": 0.05, "timeout": 8}
        sess = sessions.AntigravityHubSession("antigravity", cfg)
        asked = []

        async def on_chunk(_t):
            return None

        async def on_prompt(question, options, spec):
            asked.append((question, options, spec))
            return {"choices": [0]}          # 允许

        text, ok = asyncio.run(sess.run("清一下", on_chunk, on_prompt))
        assert ok, text
        assert asked, "审批没弹到手机上"
        assert asked[0][1] == ["允许", "拒绝"], asked[0][1]
        assert "rm -rf /tmp/x" in asked[0][0], asked[0][0]
        inter = INTERACTIONS[0]["interaction"]
        assert inter["permission"]["allow"] is True, inter
        assert inter["permission"]["scope"] == "PERMISSION_SCOPE_ONCE", inter
        print("[5/5] 审批：动作原文送到手机，允许 → allow + 只此一次 OK")

        print("\nask_hub selftest: ALL PASS")
    finally:
        srv.shutdown()
        os.environ.pop("ANTIGRAVITY_DAEMON_DIR", None)
        sessions._HUB_CACHE[0], sessions._HUB_CACHE[1] = 0.0, None


if __name__ == "__main__":
    main()
