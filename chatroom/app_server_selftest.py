"""验证 app-server JSON-RPC 客户端：握手、投任务、收到选择题、回答案、收正文。

用假 codex 可执行脚本（Python）模拟 app-server：读 stdin 的 JSON-RPC，
按 method 回响应；turn/start 后主动发一道 item/tool/requestUserInput，
收到答案再推 agent_message + turn/completed。不碰真 codex。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# 状态文件必须一开始就指到临时目录：scenario 2 会写「房间自己的线程」，
# 写到真实的 sessions_state.json 里，就会让下一次跑到「已保存」分支而漏测。
os.environ["CHATROOM_STATE"] = os.path.join(tempfile.mkdtemp(prefix="codex-state-"),
                                            "state.json")

import codex_app_server

FAKE = r'''#!__PY__
import json, sys, time

def send(o):
    sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\n")
    sys.stdout.flush()

asked = False
answered = False
for line in sys.stdin:
    line = line.strip()
    if not line: continue
    try: m = json.loads(line)
    except Exception: continue
    mid, method, p = m.get("id"), m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"id": mid, "result": {"userAgent": "fake"}})
    elif method == "thread/resume":
        if p.get("threadId") == "thr-busy":
            # 桌面版正握着这条线程：协议只允许一个写者
            send({"id": mid, "error": {"code": -32600,
                 "message": "thread thr-busy already has an active writer"}})
        else:
            send({"id": mid, "result": {"threadId": p.get("threadId")}})
    elif method == "thread/start":
        send({"id": mid, "result": {"thread": {"id": "thr-own"}}})
    elif method == "turn/start":
        send({"id": mid, "result": {"turnId": "turn-1"}})
        send({"method": "item/completed", "params": {
            "item": {"type": "agent_message", "text": "线程：" + str(p.get("threadId"))}}})
        if not asked:
            asked = True
            send({"id": 9001, "method": "item/tool/requestUserInput", "params": {
                "threadId": p.get("threadId"), "turnId": "turn-1", "itemId": "item-1",
                "isBlocking": True, "questions": [{
                    "id": "q1", "header": "方向", "question": "选 A 还是 B？",
                    "isOther": True, "isSecret": False,
                    "options": [{"label": "A 方案", "description": "快"},
                                {"label": "B 方案", "description": "稳"}],
                }],
            }})
    elif mid is not None and mid == 9001 and "result" in m:
        # 这是客户端对选择题的回应
        ans = (m.get("result") or {}).get("answers") or {}
        picked = ((ans.get("q1") or {}).get("answers") or [])
        send({"method": "item/completed", "params": {
            "item": {"type": "agent_message", "text": "你选了：" + "/".join(picked) if picked else "没选"}
        }})
        # 接着要一条命令的审批：应答必须是 {"decision": ...}
        send({"id": 9002, "method": "item/commandExecution/requestApproval", "params": {
            "threadId": p.get("threadId"), "turnId": "turn-1", "itemId": "item-2",
            "command": "rm -rf /tmp/agentroom-x", "cwd": "/tmp",
            "reason": "清理临时目录",
        }})
    elif mid is not None and mid == 9002 and "result" in m:
        decision = (m.get("result") or {}).get("decision")
        send({"method": "item/completed", "params": {
            "item": {"type": "agent_message", "text": "审批结果：" + str(decision)}
        }})
        send({"method": "turn/completed", "params": {"turnId": "turn-1"}})
'''


def main():
    py = sys.executable
    with tempfile.TemporaryDirectory() as d:
        exe = os.path.join(d, "fake-codex")
        with open(exe, "w", encoding="utf-8") as f:
            f.write(FAKE.replace("__PY__", py.replace("\\", "/")))
        os.chmod(exe, 0o755)

        cfg = {
            "app_server_cmd": [py.replace("\\", "/"), exe.replace("\\", "/")],
            "workdir": d,
            "timeout": 20,
            "sessions": {"codex": {"id": "thr-test"}},
        }
        sess = codex_app_server.CodexAppServer("codex", cfg)

        chunks = []
        prompts = []

        async def on_chunk(text):
            chunks.append(text)

        async def on_prompt(question, options, spec):
            prompts.append((question, options, spec))
            if options and options[0] == "允许一次":
                return {"choices": [0]}          # 允许一次 → accept
            return {"choices": [1], "custom": ""}   # 选 B 方案

        async def go():
            text, ok = await sess.run("测试任务", on_chunk, on_prompt)
            await sess.close()
            return text, ok

        text, ok = asyncio.run(go())

        assert ok, text
        assert prompts, "没收到选择题"
        question, options, spec = prompts[0]
        assert "选 A 还是 B" in question, question
        assert options == ["A 方案", "B 方案"], options
        assert spec["options"][0]["description"] == "快", spec
        print("[1/4] 收到结构化选择题（题面 + 选项 + 描述）OK")

        assert "B 方案" in text, text
        assert any("B 方案" in c for c in chunks), chunks
        print("[2/4] 答案回写 app-server，收到正文 OK")

        # 回答案进了 result，走的是 JSON-RPC response（不是 queue）
        assert sess._next_id >= 4, sess._next_id  # initialize + resume + turn/start
        print("[3/4] 握手/恢复/投任务三步都走了 OK")

        # 审批：卡要弹到手机上，回给 app-server 的必须是 {"decision": "accept"}
        assert len(prompts) == 2, prompts
        cmd_q, cmd_opts, cmd_spec = prompts[1]
        assert "rm -rf /tmp/agentroom-x" in cmd_q, cmd_q
        assert cmd_opts == ["允许一次", "本会话都允许", "拒绝", "中断"], cmd_opts
        assert cmd_spec["dismissible"] is False, cmd_spec
        assert "审批结果：accept" in text, text
        print("[4/4] 命令审批弹到手机，允许 → decision=accept OK")

        # ---- 场景二：绑定线程被桌面版占着 → 房间自己开一条，题照答 ----
        cfg2 = dict(cfg)
        cfg2["sessions"] = {"codex": {"id": "thr-busy"}}
        sess2 = codex_app_server.CodexAppServer("codex", cfg2)
        chunks2, prompts2 = [], []

        async def on_chunk2(text):
            chunks2.append(text)

        async def on_prompt2(question, options, spec):
            prompts2.append((question, options, spec))
            return {"choices": [0]}

        async def go2():
            text, ok = await sess2.run("测试任务", on_chunk2, on_prompt2)
            await sess2.close()
            return text, ok

        text2, ok2 = asyncio.run(go2())
        assert ok2, text2
        assert "线程：thr-own" in text2, text2          # 写的是房间自己那条
        assert prompts2, "换线程后选择题也得照弹"
        assert any("房间自己的" in c for c in chunks2), chunks2
        assert "没绑会话" not in text2, text2
        print("[5/5] 绑定线程被桌面版占着 → 房间自开一条，选择题照样弹 OK")

        print("app-server selftest: ALL PASS")


if __name__ == "__main__":
    main()
