"""Codex app-server 的 JSON-RPC 客户端——专门为了接住「选择题」这条往返。

为什么需要它：
  * codex exec --json 是单向的：stdout 会吐 request_user_input 事件，但没有回答通道；
  * codex queue 是单向投递：能把新任务投进桌面版，但回答不了「当前这一题」；
  * Codex 桌面版 allowDevtools=false，CDP 摸不到 DOM，没法模拟点击；
  * app-server 有官方的双向 JSON-RPC：服务端发 item/tool/requestUserInput，
    客户端回 {answers: {<question id>: {answers: [文字]}}}——这是唯一的正规通路。

协议要点（从 openai/codex 官方 schema/typescript 核对过）：
  envelope: {id, method, params} / {id, result} / {method, params}(通知，无 id)
  initialize: {clientInfo:{name,title,version}, capabilities:{experimentalApi:true}}
  thread/resume: {threadId, cwd}
  turn/start: {threadId, input:[{type:"text", text:"..."}]}
  server request: {id, method:"item/tool/requestUserInput", params:{threadId,turnId,itemId,
                   questions:[{id,header,question,isOther,isSecret,options:[{label,description}]}],
                   isBlocking}}
  client response: {id:<原id>, result:{answers:{<qid>:{answers:[选项文字或自定义文字]}}}}

不依赖 websockets/httpx，只用标准库 asyncio 子进程——和项目现有风格一致。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Callable

ASK_METHOD = "item/tool/requestUserInput"


class AppServerError(RuntimeError):
    pass


class CodexAppServer:
    """一条 app-server stdio 会话。一个实例对应一个 thread。"""

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = cfg
        self.proc: asyncio.subprocess.Process | None = None
        self._next_id = 1
        self._waiters: dict[object, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self._on_chunk: Callable | None = None
        self._on_prompt: Callable | None = None
        self._thread_id = ""
        self.last_steps: list[dict] = []
        self.last_fmt = "plain"
        self.started_at = 0.0
        self._agent_text: list[str] = []
        self._turn_done: asyncio.Future | None = None
        self._lock = asyncio.Lock()

    @property
    def exe(self) -> list[str]:
        """起 app-server 的完整命令。

        app_server_cmd 优先（测试和特殊安装用）；否则取 codex_cmd 的第一个
        token 解析成可执行路径，再补 "app-server"。codex_cmd 里可能有
        `{prompt}` 这种占位符，绝不能整条拿来用——那会把提示词当成子命令。
        """
        explicit = self.cfg.get("app_server_cmd")
        if explicit:
            return [str(x) for x in explicit]
        import sessions  # 复用命令解析，避免两处实现漂移
        cmd = self.cfg.get("codex_cmd") or ["codex", "exec", "{prompt}"]
        base, _ = sessions._resolve(str(cmd[0]))
        return base + ["app-server"]

    def _id(self) -> int:
        i = self._next_id
        self._next_id += 1
        return i

    async def start(self) -> None:
        """起 app-server 子进程并完成 initialize。"""
        if self.proc and self.proc.returncode is None:
            return
        exe = self.exe
        env = dict(os.environ)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *exe,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.cfg.get("workdir") or os.path.expanduser("~"),
                env=env,
            )
        except FileNotFoundError:
            raise AppServerError(f"未找到 codex 命令：{" ".join(exe)}")
        self._reader = asyncio.create_task(self._read_loop(), name="app-server-reader")
        init = await self.request("initialize", {
            "clientInfo": {"name": "agentroom", "title": "Agent Room", "version": "2.6.41"},
            "capabilities": {"experimentalApi": True, "requiredHumanApproval": True},
        })
        if not isinstance(init, dict):
            raise AppServerError("initialize 没返回有效结果")

    async def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except (ValueError, UnicodeDecodeError):
                continue
            await self._dispatch(msg)
        # 进程退出：把所有等着的请求唤醒成错误
        for fut in list(self._waiters.values()):
            if not fut.done():
                fut.set_exception(AppServerError("app-server 已退出"))

    async def _dispatch(self, msg: dict) -> None:
        mid = msg.get("id")
        if mid is not None and ("result" in msg or "error" in msg):
            fut = self._waiters.pop(mid, None)
            if fut and not fut.done():
                if "error" in msg:
                    fut.set_exception(AppServerError(str(msg["error"])))
                else:
                    fut.set_result(msg.get("result"))
            return

        method = str(msg.get("method") or "")
        if mid is not None and method == ASK_METHOD:
            # 服务端向我们要答案：转给上层 on_prompt，回写 JSON-RPC response
            asyncio.create_task(self._handle_ask(mid, msg.get("params") or {}))
            return
        if method == "item/commandExecution/requestApproval":
            asyncio.create_task(self._handle_approval(mid, msg.get("params") or {}))
            return
        # 通知：正文增量 / turn 结束
        await self._handle_notification(method, msg.get("params") or {})

    async def request(self, method: str, params: dict | None = None, timeout: float = 60) -> object:
        assert self.proc and self.proc.stdin
        i = self._id()
        fut = asyncio.get_running_loop().create_future()
        self._waiters[i] = fut
        frame = {"id": i, "method": method, "params": params or {}}
        self.proc.stdin.write((json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._waiters.pop(i, None)

    def respond(self, request_id: object, result: dict) -> None:
        """回应服务端发来的 request（选择题 / 审批）。"""
        if not self.proc or not self.proc.stdin:
            return
        frame = {"id": request_id, "result": result}
        self.proc.stdin.write((json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8"))

    async def _handle_ask(self, request_id: object, params: dict) -> None:
        questions = params.get("questions") or []
        if not questions or not self._on_prompt:
            self.respond(request_id, {"answers": {}})
            return
        # 一道题就走原来的单选/多选；多道题把各题拼成一个题面，选项用第一题的。
        # 简化是刻意的：手机面板一次只答一题，多题场景先把第一题答了让 agent 继续。
        q = questions[0]
        opts = [
            {"label": str(o.get("label") or ""), "description": str(o.get("description") or "")}
            for o in (q.get("options") or [])
        ]
        labels = [o["label"] for o in opts]
        header = str(q.get("header") or "")
        question = str(q.get("question") or "")
        spec = {
            "options": opts,
            "multiSelect": False,
            "allowCustomAnswer": bool(q.get("isOther", True)),
            "dismissible": not bool(params.get("isBlocking", True)),
        }
        answer = await self._on_prompt(f"{header}\n{question}".strip(), labels, spec)
        # 答案统一成文字数组：选项是序号，自定义是文字
        picked: list[str] = []
        if isinstance(answer, dict):
            for c in (answer.get("choices") or []):
                try:
                    ci = int(c)
                    if 0 <= ci < len(labels):
                        picked.append(labels[ci])
                except (TypeError, ValueError):
                    pass
            custom = str(answer.get("custom") or "").strip()
            if custom:
                picked.append(custom)
            if answer.get("dismiss"):
                picked = []
        else:
            try:
                ci = int(answer)
                if 0 <= ci < len(labels):
                    picked = [labels[ci]]
            except (TypeError, ValueError):
                pass
        qid = str(q.get("id") or "")
        self.respond(request_id, {"answers": {qid: {"answers": picked}}})

    async def _handle_approval(self, request_id: object, params: dict) -> None:
        """命令审批：没有专门 UI 时按服务端要求回 accept/decline/cancel。"""
        self.respond(request_id, "decline")

    async def _handle_notification(self, method: str, params: dict) -> None:
        if method == "item/updated" or method == "item/completed":
            item = params.get("item") or {}
            t = str(item.get("type") or "")
            if t == "agent_message":
                text = str(item.get("text") or "")
                if text:
                    self._agent_text.append(text)
                    if self._on_chunk:
                        ret = self._on_chunk(text)
                        if asyncio.iscoroutine(ret):
                            await ret
            elif t in ("command_execution", "file_change", "reasoning", "mcp_tool_call"):
                import sessions as _s
                st = _s._step_of(item, {"task_id": getattr(self, "task_id", ""),
                                     "agent_id": self.agent_id,
                                     "workdir": self.cfg.get("workdir") or ""})
                if st:
                    self.last_steps.append(st)
        elif method in ("turn/completed", "thread/turnCompleted"):
            if self._turn_done and not self._turn_done.done():
                self._turn_done.set_result(True)

    async def run(self, prompt: str, on_chunk=None, on_prompt=None) -> tuple[str, bool]:
        """把一个 prompt 投进已绑定的 thread，等到这一轮结束。"""
        await self.start()
        self._on_chunk = on_chunk
        self._on_prompt = on_prompt
        self._agent_text = []
        self.last_steps = []
        self._turn_done = asyncio.get_running_loop().create_future()

        tid = str((self.cfg.get("sessions") or {}).get(self.agent_id, {}).get("id") or "").strip()
        if not tid:
            return "[没绑会话] 先在面板一键接管 Codex 会话。", False
        try:
            await self.request("thread/resume", {"threadId": tid, "cwd": self.cfg.get("workdir")},
                               timeout=60)
            await self.request("turn/start", {
                "threadId": tid,
                "input": [{"type": "text", "text": prompt}],
                "cwd": self.cfg.get("workdir"),
            }, timeout=60)
            timeout = float(self.cfg.get("timeout") or 900)
            await asyncio.wait_for(asyncio.shield(self._turn_done), timeout=timeout)
        except asyncio.TimeoutError:
            return "[等待 app-server 超时] 这一轮没等到 turn 结束。", False
        except AppServerError as exc:
            return f"[app-server 失败] {exc}", False
        return "\n\n".join(self._agent_text).strip() or "(无输出)", True

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self.proc:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), timeout=5)
            except (ProcessLookupError, asyncio.TimeoutError):
                pass
            self.proc = None
