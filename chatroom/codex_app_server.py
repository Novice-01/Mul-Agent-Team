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
import subprocess
import time
from typing import Callable

ASK_METHOD = "item/tool/requestUserInput"

# 「这台机器上的 codex 到底认不认 app-server」的答案缓存：命令 → (问到的时间, 结论, 原因)。
# 面板一次刷新会连着问好几遍「codex 走哪条通道」，每次都 fork 一个 codex 太浪费。
_CHAN_CACHE: dict[tuple, tuple[float, bool, str]] = {}
_CHAN_TTL = 120.0


def cmd_of(cfg: dict) -> list[str]:
    """起 app-server 的完整命令。测试和特殊安装可用 app_server_cmd 覆盖。"""
    explicit = cfg.get("app_server_cmd")
    if explicit:
        if isinstance(explicit, str):
            return [explicit]
        return [str(x) for x in explicit]
    import sessions  # 复用命令解析，避免两处实现漂移
    cmd = cfg.get("codex_cmd") or ["codex", "exec", "{prompt}"]
    base, _ = sessions._resolve(str(cmd[0]))
    return base + ["app-server"]


def available(cfg: dict) -> tuple[bool, str]:
    """codex 这条通道能不能双向。返回 (能用, 为什么)。

    为什么需要问这一句：queue 是单向投递——消息进得去，答案出不来，所以
    「要不要你点」这类问题它答不了。app-server 是唯一能答的通道，可是老版本
    codex 根本没有这个子命令，硬切会让每次派活都失败。于是判一句再定，
    起得来就双向、起不来就退回投递，让用户不必记这个开关。
    """
    force = (os.environ.get("AGENTROOM_CODEX_CHANNEL") or "").strip().lower()
    if force in ("queue", "cooperative"):
        return False, f"AGENTROOM_CODEX_CHANNEL={force}"
    if force in ("app-server", "appserver"):
        return True, f"AGENTROOM_CODEX_CHANNEL={force}"
    if cfg.get("app_server_cmd"):
        # 显式给了启动命令就是「我说了算」，不再去探——测试用的假服务端经不起 --help
        return True, "配置里指定了 app_server_cmd"

    exe = cmd_of(cfg)
    key = tuple(exe) + (str(cfg.get("app_server_model") or ""),)
    now = time.time()
    hit = _CHAN_CACHE.get(key)
    if hit and now - hit[0] < _CHAN_TTL:
        return hit[1], hit[2]
    ok, why = _probe(exe)
    _CHAN_CACHE[key] = (now, ok, why)
    return ok, why


def _probe(exe: list[str]) -> tuple[bool, str]:
    """`codex app-server --help`：认得这个子命令就退出 0。

    只探子命令存不存在，不起真服务——真起来会占住一条 thread，而这里只是
    想知道「有没有这个口」。3 秒足够，慢就是不对劲。
    """
    try:
        out = subprocess.run(exe + ["--help"], capture_output=True, text=True, timeout=3)
    except FileNotFoundError:
        return False, f"没找到 {exe[0]}"
    except subprocess.TimeoutExpired:
        return False, "问 --help 超时（codex 卡住了？）"
    except OSError as exc:
        return False, f"起不来：{exc}"
    blob = (out.stdout or "") + (out.stderr or "")
    if out.returncode != 0:
        first = next((ln.strip() for ln in blob.splitlines() if ln.strip()), "")
        return False, f"这个 codex 没有 app-server 子命令" + (f"（{first[:60]}）" if first else "")
    return True, "app-server 可用"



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
        # 这一轮的报错（模型 404、重连失败…）。有正文时当噪音，没正文时它才是结论。
        self._errors: list[str] = []
        self._turn_done: asyncio.Future | None = None
        self._lock = asyncio.Lock()

    @property
    def exe(self) -> list[str]:
        """起 app-server 的完整命令，见 cmd_of()。"""
        return cmd_of(self.cfg)

    @property
    def model(self) -> str:
        """这一轮用哪个模型。

        必须显式传：app-server 的 turn/start 不传 model 时会用全局默认，而
        `~/.codex/config.toml` 里的默认未必是能用的那个（本机实测直接
        404 Model "gpt-image-2" is not supported）。`codex exec` 那条老路
        是用 `-m` 指定的，这里就从同一处取，两条通道才不会各说各话。
        """
        explicit = str(self.cfg.get("app_server_model") or "").strip()
        if explicit:
            return explicit
        cmd = [str(x) for x in (self.cfg.get("codex_cmd") or [])]
        for i, tok in enumerate(cmd[:-1]):
            if tok in ("-m", "--model"):
                nxt = cmd[i + 1]
                if not nxt.startswith("{") and not nxt.startswith("-"):
                    return nxt
        return ""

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
        # 三种审批走同一个决策字段（accept / acceptForSession / decline / cancel）
        if method in ("item/commandExecution/requestApproval",
                      "item/fileChange/requestApproval"):
            asyncio.create_task(self._handle_approval(mid, msg.get("params") or {},
                                                      method=method))
            return
        if method == "item/permissions/requestApproval":
            # 「额外权限」的应答是一个 GrantedPermissionProfile，形状复杂到没法
            # 在手机上拼。空授权 = 不额外放权，等于按原沙箱继续，不假装同意。
            asyncio.create_task(self._handle_permissions(mid, msg.get("params") or {}))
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

    async def _handle_approval(self, request_id: object, params: dict,
                               method: str = "item/commandExecution/requestApproval") -> None:
        """命令审批：弹一张卡问人，别再替人拒绝。

        上一版没有 UI 就直接回 "decline"，两个问题都真的：一是人在手机上什么
        都看不到，命令被无声拒掉，只能从失败结果里猜；二是应答必须是
        {"decision": ...}（见 CommandExecutionRequestApprovalResponse），裸字符串
        根本对不上 schema。
        """
        cmd = str(params.get("command") or "").strip()
        cwd = str(params.get("cwd") or "").strip()
        reason = str(params.get("reason") or "").strip()
        if method == "item/fileChange/requestApproval" and not cmd:
            files = params.get("files") or params.get("paths") or []
            shown = "、".join(str(f) for f in list(files)[:5]) if isinstance(files, (list, tuple)) else str(files)
            cmd = ("它要改这些文件：" + shown) if shown else "它要改几个文件"
        if not self._on_prompt:
            self.respond(request_id, {"decision": "decline"})
            return
        body = cmd or "（它想执行一个需要你同意的操作）"
        if cwd:
            body += f"\n\n目录：{cwd}"
        if reason:
            body += f"\n原因：{reason}"
        labels = ["允许一次", "本会话都允许", "拒绝", "中断"]
        spec = {
            "options": [
                {"label": labels[0], "description": "只放这一条"},
                {"label": labels[1], "description": "同类命令不再问"},
                {"label": labels[2], "description": "它换个做法"},
                {"label": labels[3], "description": "这一轮直接停"},
            ],
            "multiSelect": False,
            "allowCustomAnswer": False,
            "dismissible": False,
        }
        answer = await self._on_prompt(body, labels, spec)
        pick = None
        if isinstance(answer, dict):
            raw = answer.get("choices")
            if raw is None and "choice" in answer:
                raw = [answer["choice"]]
            for c in (raw or []):
                if isinstance(c, int) and 0 <= c < len(labels):
                    pick = c
                    break
        elif isinstance(answer, int) and 0 <= answer < len(labels):
            pick = answer
        decision = ("accept", "acceptForSession", "decline", "cancel")[pick if pick is not None else 2]
        self.respond(request_id, {"decision": decision})

    async def _handle_permissions(self, request_id: object, params: dict) -> None:
        """额外权限申请：回一个空授权（不放权），按原沙箱继续。

        应答要的是 GrantedPermissionProfile，形状复杂到没法在手机上拼；
        空授权等于「不给额外权限」，比假装同意安全，也不会把这一轮卡死。
        """
        self.respond(request_id, {"permissions": {}, "scope": "turn"})

    # app-server 的 item 类型是 camelCase（agentMessage / commandExecution…），
    # 而下游 _step_of 和正文提取都按 snake_case 写。命名对不上的后果不是报错，
    # 是「正文永远是 (无输出)」——所以在这里统一一次，而不是两边各写一套。
    _ITEM_ALIAS = {
        "agentMessage": "agent_message",
        "commandExecution": "command_execution",
        "fileChange": "file_change",
        "mcpToolCall": "mcp_tool_call",
        "reasoning": "reasoning",
        "userMessage": "user_message",
    }

    async def _handle_notification(self, method: str, params: dict) -> None:
        if method in ("item/updated", "item/completed"):
            item = dict(params.get("item") or {})
            raw = str(item.get("type") or "")
            t = self._ITEM_ALIAS.get(raw, raw)
            item["type"] = t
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
        elif method in ("error", "turn/error"):
            msg = str((params.get("error") or {}).get("message") or params.get("message") or "")
            if msg:
                self._errors.append(msg)
        elif method in ("turn/completed", "thread/turnCompleted"):
            if self._turn_done and not self._turn_done.done():
                self._turn_done.set_result(True)

    # ------------------------------------------------------------ 线程归属
    def _load_own(self) -> dict:
        import sessions as _s
        data = (_s._load_state() or {}).get("codex_app_server") or {}
        return data if isinstance(data, dict) else {}

    def _save_own(self, bound: str, thread: str) -> None:
        import sessions as _s
        st = _s._load_state() or {}
        st["codex_app_server"] = {"bound": bound, "thread_id": thread}
        _s._save_state(st)

    async def _attach(self, bound: str, on_chunk=None) -> str:
        """拿到一条「这个进程真能写」的线程 id。

        面板绑的那条是首选。但桌面版开着的时候握着它的写权限，app-server 只能
        回 `already has an active writer`：一条线程同时只能有一个写者，这是协议
        层面的硬限制，不是重试能绕过的。fork 也不可行——带历史 fork 要等它把整条
        轨迹重新灌一遍，几千步的会话会卡几分钟（实测 >280s 没回），得不偿失。

        所以这时候开一条「房间自己的」线程：快、干净、能收选择题和审批。id 记进
        state，后续任务都续在那条上（不然每轮都新开一条）。这件事必须在消息里
        说清楚——人在桌面上找不到自己刚派的那句话，是会困惑的。
        """
        cwd = self.cfg.get("workdir")
        saved = self._load_own()
        if saved.get("thread_id") and saved.get("bound") == bound:
            try:
                await self.request("thread/resume",
                                   {"threadId": saved["thread_id"], "cwd": cwd}, timeout=60)
                return str(saved["thread_id"])
            except AppServerError:
                pass          # 房间那条被删了：退回绑定那条重新判定
        try:
            await self.request("thread/resume", {"threadId": bound, "cwd": cwd}, timeout=60)
            return bound
        except AppServerError as exc:
            # 两种情况都得自己开一条，不能把这一轮直接判死：
            #   active writer —— 桌面版正握着这条会话的写权限（最常见，桌面版开着就这样）
            #   no rollout    —— 绑的那条已经没有轨迹文件了（会话被删/换机器/刚建没跑过）
            # 以前只放过 active writer，后一种会把错误原样抛给用户，症状是
            # 「刚接管完，第一次派活就报错」。
            why = str(exc)
            if "active writer" not in why and "no rollout" not in why and "not found" not in why:
                raise
        r = await self.request("thread/start", {"cwd": cwd}, timeout=60)
        new_id = str(((r or {}).get("thread") or {}).get("id") or "")
        if not new_id:
            raise AppServerError("thread/start 没返回新的 thread id")
        self._save_own(bound, new_id)
        if on_chunk:
            if "active writer" in why:
                note = ("_（桌面版正开着那条会话，它不让第二个写者进；这轮我开了一条"
                        "房间自己的 Codex 会话。想接着原来那条，把桌面版里那条关掉再发一次。）_")
            else:
                note = ("_（绑定那条会话的轨迹已经不在了，我在房间里新开了一条；"
                        "要换回原来那条，去面板重新接管一次。）_")
            ret = on_chunk(note)
            if asyncio.iscoroutine(ret):
                await ret
        return new_id

    async def run(self, prompt: str, on_chunk=None, on_prompt=None) -> tuple[str, bool]:
        """把一个 prompt 投进已绑定的 thread，等到这一轮结束。"""
        await self.start()
        self._on_chunk = on_chunk
        self._on_prompt = on_prompt
        self._agent_text = []
        self._errors = []
        self.last_steps = []
        self._turn_done = asyncio.get_running_loop().create_future()

        tid = str((self.cfg.get("sessions") or {}).get(self.agent_id, {}).get("id") or "").strip()
        if not tid:
            return "[没绑会话] 先在面板一键接管 Codex 会话。", False
        try:
            tid = await self._attach(tid, on_chunk)
            params = {
                "threadId": tid,
                "input": [{"type": "text", "text": prompt}],
                "cwd": self.cfg.get("workdir"),
                # 审批策略显式下发，不靠用户机器上 config.toml 的默认值。
                # 默认值可能是 never（全自动）——那样它永远不问，手机上自然也
                # 就没有可点的卡片；用户会以为「审批功能坏了」。
                # require_approval=true → on-request：要越界（写盘/联网/越出工作区）
                # 就停下来问，问到的是我们，再推到手机上。
                "approvalPolicy": "on-request" if self.cfg.get("require_approval", True) else "never",
            }
            if self.model:
                params["model"] = self.model
            await self.request("turn/start", params, timeout=60)
            timeout = float(self.cfg.get("timeout") or 900)
            await asyncio.wait_for(asyncio.shield(self._turn_done), timeout=timeout)
        except asyncio.TimeoutError:
            return "[等待 app-server 超时] 这一轮没等到 turn 结束。", False
        except AppServerError as exc:
            return f"[app-server 失败] {exc}", False
        text = "\n\n".join(self._agent_text).strip()
        if text:
            return text, True
        # 一句正文都没有、只有报错：这不是「无输出」，是这一轮真的失败了。
        # 以前这里返回 (无输出)+成功，手机上看不出模型根本没跑起来。
        if self._errors:
            return self._errors[-1], False
        return "(无输出)", True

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
