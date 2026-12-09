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
        send({"id": mid, "result": {"threadId": p.get("threadId")}})
    elif method == "turn/start":
        send({"id": mid, "result": {"turnId": "turn-1"}})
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
    elif mid is not None and "result" in m:
        # 这是客户端对选择题的回应
        ans = (m.get("result") or {}).get("answers") or {}
        picked = ((ans.get("q1") or {}).get("answers") or [])
        answered = bool(picked)
        send({"method": "item/completed", "params": {
            "item": {"type": "agent_message", "text": "你选了：" + "/".join(picked) if picked else "没选"}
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

        print("app-server selftest: ALL PASS")


if __name__ == "__main__":
    main()
