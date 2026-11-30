"""验证 MCP 通道：用官方客户端连上 mcp_server.py，列出工具并真实调用。

运行：python mcp_selftest.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PORT = 8097
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "mcp-test"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def wait_ready(proc: subprocess.Popen, seconds: int = 20) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit("服务提前退出")
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.3)
    raise SystemExit("服务启动超时")


async def main() -> None:
    tmp = tempfile.mkdtemp()
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({
            "token": TOKEN, "port": PORT, "base_url": BASE,
            "workdir": tmp, "codex_cmd": ["codex-not-installed", "exec", "{prompt}"],
            "auto_agents": ["codex", "workbuddy", "antigravity"],
            "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cooperative"},
            "require_approval": True,
        }, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = os.path.join(tmp, "room.db")

    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BASE_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        wait_ready(server)
        print("[1/4] 服务端就绪")

        params = StdioServerParameters(
            command=sys.executable,
            args=[os.path.join(BASE_DIR, "mcp_server.py"), "--agent", "workbuddy"],
            env=env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = sorted(t.name for t in tools.tools)
                print("[2/4] MCP 工具：", ", ".join(names))
                assert set(names) == {"room_pull", "room_say", "room_status", "room_done", "room_who"}, names

                # 我在网页发一条，WorkBuddy 的 MCP 会话应该能拉到
                req = urllib.request.Request(
                    BASE + "/api/send",
                    data=json.dumps({"content": "/w 看看 data 目录"}).encode(),
                    headers={"Content-Type": "application/json", "x-token": TOKEN},
                )
                urllib.request.urlopen(req, timeout=10).read()

                r = await session.call_tool("room_pull", {})
                text = r.content[0].text
                assert "看看 data 目录" in text, text[:300]
                print("[3/4] room_pull 拿到待办：", text.splitlines()[1][:40])

                r = await session.call_tool("room_status", {"activity": "正在列目录"})
                assert "状态已更新" in r.content[0].text

                r = await session.call_tool("room_say", {"text": "目录里有 2 个 csv"})
                assert "已发送" in r.content[0].text

                r = await session.call_tool("room_who", {})
                assert "Codex" in r.content[0].text
                print("[4/4] status / say / who 均可用")

        state = json.loads(urllib.request.urlopen(
            urllib.request.Request(BASE + "/api/state", headers={"x-token": TOKEN}), timeout=10).read())
        senders = {m["sender"] for m in state["messages"]}
        assert "workbuddy" in senders, senders
        print("\n房间消息发送者：", sorted(senders))
        print("MCP 通道全部通过。")
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    asyncio.run(main())
