"""会话适配器。

服务端要"操作 agent 的会话输入输出"，但三家的能力不一样：

  Codex        —— 服务端可以真正接管：拉起子进程，写 prompt，读 stdout。
                  会话连续性靠 --continue 续上同一个 thread。
  WorkBuddy    —— 没有入站接口。服务端只能把任务投进队列，由它自己的会话
  Antigravity     通过 MCP 工具来取（room_pull），干完再调 room_say 回信。

所以统一成两个类：DuplexSession（双工）和 CooperativeSession（协作式）。
对手机客户端来说没有区别，都表现为"我发一句，agent 回一句"。
"""

from __future__ import annotations

import asyncio
import os
import shutil


def _resolve(exe: str) -> tuple[list[str], bool]:
    path = shutil.which(exe)
    if not path:
        return [exe], False
    if path.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", path], True
    return [path], True


class DuplexSession:
    """服务端真正持有会话：写输入、读输出、保持同一 thread。"""

    kind = "duplex"

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = cfg
        self.started = False

    def _build(self, prompt: str, resume: bool) -> list[str]:
        tpl = self.cfg.get("codex_cmd") or ["codex", "exec", "{prompt}"]
        sess = (self.cfg.get("sessions") or {}).get(self.agent_id) or {}
        sid = str(sess.get("id") or "")
        args = [a.replace("{prompt}", prompt).replace("{session}", sid) for a in tpl]
        args = [a for a in args if a != ""]
        if resume and len(args) >= 2 and "--continue" not in args:
            args = [args[0], args[1], "--continue"] + args[2:]
        base, _ = _resolve(args[0])
        return base + args[1:]

    async def run(self, prompt: str, on_chunk) -> tuple[str, bool]:
        """返回 (完整输出, 是否成功)。on_chunk 每读到一行调用一次。"""
        cwd = self.cfg.get("workdir") or os.path.expanduser("~")
        for attempt in (0, 1):
            resume = self.started and self.cfg.get("codex_resume", True) and attempt == 0
            cmd = self._build(prompt, resume)
            buf: list[str] = []
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=cwd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
            except FileNotFoundError:
                return "[未找到 codex 命令] 请检查 config.json 的 codex_cmd 或 PATH。", False

            assert proc.stdout is not None
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace")
                buf.append(line)
                await on_chunk(line)
            await proc.wait()
            text = "".join(buf).strip()

            if proc.returncode == 0:
                self.started = True
                return text or "(无输出)", True

            # 续会话失败（首次运行或 thread 已失效）→ 不带 --continue 重试一次
            if resume:
                self.started = False
                continue
            return f"[退出码 {proc.returncode}]\n{text}", False

        return "(未执行)", False


class DriverUnavailable(RuntimeError):
    """CDP 连不上（IDE 没开调试端口 / 页面还没起）。"""


class CDPSession:
    """通过调试端口直接操作 IDE 的会话：写输入、点发送、读回复。"""

    kind = "duplex"

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = (cfg.get("drivers") or {}).get(agent_id) or {}
        self._driver = None

    async def ensure(self) -> None:
        if self._driver is not None:
            return
        from drivers.cdp import CDPDriver

        if not self.cfg.get("cdp_url"):
            raise DriverUnavailable("没有配置 cdp_url")
        try:
            self._driver = await CDPDriver(self.cfg).connect()
        except Exception as exc:
            raise DriverUnavailable(str(exc)) from exc

    async def run(self, prompt: str, on_chunk) -> tuple[str, bool]:
        from drivers.cdp import CDPDriver

        for attempt in (0, 1):
            try:
                await self.ensure()
                text = await self._driver.ask(prompt, on_chunk)
                return text or "(无输出)", True
            except DriverUnavailable as exc:
                return f"[CDP 不可用] {exc}", False
            except Exception as exc:
                # 连接断了（IDE 重启等）→ 丢掉重连一次
                try:
                    if self._driver:
                        await self._driver.close()
                except Exception:
                    pass
                self._driver = None
                if attempt == 1:
                    return f"[CDP 操控失败] {exc}", False
        return "(未执行)", False


class CooperativeSession:
    """服务端只投递任务；会话自己通过 MCP 来取，干完自己回信。"""

    kind = "cooperative"

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = cfg

    async def run(self, prompt: str, on_chunk) -> tuple[str, bool]:
        # 真正的执行发生在对方会话里，这里不产生输出
        return "", True


def build(agent_id: str, cfg: dict):
    mode = (cfg.get("session_mode") or {}).get(agent_id, "cooperative")
    if mode == "cdp":
        return CDPSession(agent_id, cfg)
    if mode == "duplex":
        return DuplexSession(agent_id, cfg)
    return CooperativeSession(agent_id, cfg)
