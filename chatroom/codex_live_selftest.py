"""真 codex 的审批往返：派活 → 它停下来要点头 → 我们答 → 它接着做。

假 codex 只能证明我们认得自己编的协议；真 codex 才能证明
`item/commandExecution/requestApproval` 真的会发过来、我们的回包它真的收。
不联网干活，只让它碰一个需要审批的网络请求。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# 状态文件指到临时目录：别把「房间自己的线程」写进真实 sessions_state.json
STATE = os.path.join(tempfile.mkdtemp(prefix="codex-live-"), "state.json")
os.environ["CHATROOM_STATE"] = STATE

import codex_app_server as C

CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"


async def main() -> int:
    work = tempfile.mkdtemp(prefix="codex-live-work-")
    cfg = {
        "codex_cmd": [CODEX, "exec", "-m", "gpt-6-sol", "{prompt}"],
        "workdir": work,
        "require_approval": True,
        "timeout": 240,
        "sessions": {"codex": {"id": ""}},
    }
    print("codex:", CODEX)
    print("verify（真起一次+握手）:", await C.verify(cfg))

    sess = C.CodexAppServer("codex", cfg)
    await sess.start()
    print("[1] 握手 OK")

    tid = ""
    d = await sess.request("thread/start", {"cwd": work, "approvalPolicy": "on-request"}, timeout=60)
    tid = str((d or {}).get("threadId") or (d or {}).get("thread", {}).get("id") or "")
    assert tid, d
    print("[2] 开了线程:", tid[:12], "…")
    cfg["sessions"]["codex"]["id"] = tid

    prompts = []

    async def on_prompt(question, options, meta=None):
        prompts.append((question, list(options or [])))
        print(f"[问] {question[:160]}")
        for i, o in enumerate(options or []):
            print(f"     {i + 1}. {o}")
        # 只放行第一条（通常就是那条网络/写盘审批），其余一律拒绝，避免它真跑
        return {"choices": [0]} if len(prompts) == 1 else {"dismiss": True}

    asked = asyncio.Event()

    async def on_chunk(text):
        if text and not text.startswith("\n\n"):
            print("   ·", text.strip()[:100])

    try:
        text, ok = await sess.run(
            "请执行 `curl -sS -o /dev/null -w '%{http_code}' https://example.com` "
            "并把返回的状态码告诉我。只跑这一条命令，不要做别的。",
            on_chunk, on_prompt)
        print("\n[3] 结论:", ok)
        print("正文:", (text or "")[:400])
        print("问过几次:", len(prompts))
        if not prompts:
            print("!! 没收到任何审批请求——真 codex 的审批没走到我们这里")
            return 5
    finally:
        await sess.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
