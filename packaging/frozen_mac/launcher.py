"""macOS 自包含包的入口（PyInstaller 的 entry script）。

同一个二进制分发两条命令：

    AgentRoom                          桌面窗口 + 服务
    AgentRoom --mcp --agent workbuddy   MCP stdio 服务器（给 WorkBuddy 用）

为什么合成一个二进制：.app 里只有一个可执行文件最省事，两条路径共用同一套
内核和依赖，不必再维护第二个包。
"""

from __future__ import annotations

import sys


def _ensure_streams() -> None:
    """GUI 模式下 stdout/stderr 是 None，任何 print 都会炸。

    落到 ~/Library/Logs/AgentRoom.log，和薄壳版启动脚本重定向的位置保持一致，
    这样排查问题时看的地方没变。
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    from pathlib import Path

    log = Path.home() / "Library" / "Logs" / "AgentRoom.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log, "a", buffering=1, encoding="utf-8", errors="replace")
    sys.stdout = sys.stdout or handle
    sys.stderr = sys.stderr or handle


def main() -> None:
    _ensure_streams()

    if "--mcp" in sys.argv:
        # 去掉自己的开关，把 --agent 原样留给 mcp_server 的 argparse
        sys.argv = [a for a in sys.argv if a != "--mcp"]
        import mcp_server

        print(f"[agent-room] MCP 启动（{sys.argv}）", file=sys.stderr)
        mcp_server.mcp.run()
        return

    import app_main

    app_main.main()


if __name__ == "__main__":
    main()
