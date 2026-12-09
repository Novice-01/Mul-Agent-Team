"""会话适配器。

服务端要"操作 agent 的会话输入输出"，但三家的能力不一样：

  Codex        —— 服务端可以真正接管：拉起子进程，写 prompt，读 stdout。
                  会话连续性靠 `codex exec resume <thread>` 续上同一个 thread。
                  桌面版另外有队列入口（`codex queue`），能投进活会话。
  WorkBuddy    —— 没有入站接口。服务端只能把任务投进队列，由它自己的会话
                  通过 MCP 工具来取（room_pull），干完再调 room_say 回信。
  Antigravity  —— 它自己的 language_server 在本地开了 agent 接口（随机端口 +
                  CSRF，写在 daemon/hub_<pid>.json）。服务端直接 POST 进去，
                  同一条会话继续跑。不用 CDP，也不用重启应用。

所以统一成两个类：DuplexSession（双工）和 CooperativeSession（协作式）。
对手机客户端来说没有区别，都表现为"我发一句，agent 回一句"。
"""

from __future__ import annotations

import asyncio
import glob
import json
import os
import shutil
import time
import urllib.error
import urllib.request

import artifacts
from drivers import rollout

PROMPT = "{prompt}"
SESSION = "{session}"
DEFAULT_TPL = ["codex", "exec", PROMPT]

# 记住「每个 agent 续的是哪个 thread」。放独立文件而不是 config.json，
# 是为了避免运行期改配置（面板正在编辑时会互相打架）。
STATE_PATH = os.environ.get("CHATROOM_STATE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "sessions_state.json"
)


def _resolve(exe: str) -> tuple[list[str], bool]:
    path = shutil.which(exe)
    if not path:
        return [exe], False
    if path.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", path], True
    return [path], True


def _render(tpl: list[str], prompt: str, sid: str) -> list[str]:
    out = [a.replace(PROMPT, prompt).replace(SESSION, sid) for a in tpl]
    return [a for a in out if a != ""]


def _insert_after(tpl: list[str], anchor: str, extra: list[str]) -> list[str] | None:
    try:
        i = tpl.index(anchor)
    except ValueError:
        return None
    return tpl[: i + 1] + extra + tpl[i + 1:]


# 这些才说明「那个 thread 真的没了」，值得换一个新会话重试。
# 别把 403、超时、rate limit 混进来——它们重试也不会好。
_STALE_THREAD = (
    "no rollout found",
    "rollout not found",
    "thread not found",
    "no such thread",
    "unknown thread",
    "invalid thread",
    "session not found",
    "conversation not found",
    "failed to resume",
    "cannot resume",
    "no conversation found",
)


def _stale_thread(detail: str) -> bool:
    low = (detail or "").lower()
    return any(k in low for k in _STALE_THREAD)


# ---------------------------------------------------------------- 会话状态
def _load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    try:
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_PATH)
    except Exception:
        pass                              # 记不住也不影响执行，下次退回 --last


def _clip(s, n: int = 200) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


# 单条步骤最多留这么多字符。整个过程是要塞进 meta 随消息发给手机的，
# 一条命令输出几万行会把整条消息撑到几 MB，得不偿失。
# 超出的部分不再直接丢弃，而是落盘成产物，步骤里只留一个附件入口。
_STEP_DETAIL_MAX = 4000


def _keep(data: str, name: str, kind: str, ctx: dict) -> dict | None:
    """把一段较大的内容落盘。失败就当没有附件——不能让它影响 agent 正常干活。"""
    try:
        art = artifacts.save(data.encode("utf-8", errors="replace"), name, kind,
                             task_id=ctx.get("task_id"), agent_id=ctx.get("agent_id"))
        return {"id": art["id"], "name": art["name"], "size": art["size"]}
    except Exception:
        return None


def _step_of(item: dict, ctx: dict | None = None) -> dict | None:
    ctx = ctx or {}
    """把 codex 的一个非正文 item 折成一步过程记录。

    codex 不同版本的字段名有过变动（command/cmd、output/aggregated_output），
    这里对每个字段都做兼容；认不出来的 item 返回 None 直接忽略——
    宁可少显示一步，也不要往界面里塞一段 {"type":"unknown"} 的垃圾。
    """
    t = str(item.get("type") or "")
    if t == "command_execution":
        cmd = item.get("command") or item.get("cmd") or ""
        if isinstance(cmd, list):
            cmd = " ".join(str(c) for c in cmd)
        out = item.get("aggregated_output") or item.get("output") or ""
        if isinstance(out, list):
            out = "\n".join(str(x) for x in out)
        detail = str(out)
        step = {"type": "command", "title": "$ " + _clip(cmd),
                "detail": detail, "status": str(item.get("status") or "")}
        if len(detail) > _STEP_DETAIL_MAX:
            attach = _keep(detail, f"命令输出-{ctx.get('task_id') or 'task'}.txt",
                           "command_output", ctx)
            step["detail"] = (detail[:_STEP_DETAIL_MAX]
                              + ("\n…（完整输出见附件）" if attach
                                 else "\n…（输出过长，已截断）"))
            if attach:
                step["artifact"] = attach
        code = item.get("exit_code")
        if isinstance(code, int):
            step["exit_code"] = code
        return step

    if t == "file_change":
        lines: list[str] = []
        paths: list[str] = []
        changes = item.get("changes") or item.get("files") or []
        if isinstance(changes, list):
            for c in changes:
                if isinstance(c, dict):
                    p = c.get("path") or c.get("file") or ""
                    k = str(c.get("kind") or c.get("change") or "").strip()
                    if p:
                        paths.append(str(p))
                        lines.append((k + " " + str(p)).strip())
                elif isinstance(c, str):
                    paths.append(c)
                    lines.append(c)
        if not lines:
            p = item.get("path") or ""
            if p:
                paths.append(str(p))
                lines.append(str(p))
        if not lines:
            return None
        step = {"type": "file", "title": "修改文件", "detail": "\n".join(lines)}

        # 「改了哪个文件」只是描述；手机上真正有用的是能把改完的文件拿下来。
        # 只从 workdir 里读，且必须确认路径没跑到 workdir 外面去。
        atts: list[dict] = []
        workdir = os.path.abspath(str(ctx.get("workdir") or ""))
        for path in dict.fromkeys(paths):
            try:
                if not workdir:
                    break
                full = os.path.abspath(os.path.join(workdir, path))
                if os.path.commonpath([full, workdir]) != workdir:
                    continue
                if not os.path.isfile(full) or os.path.getsize(full) > artifacts.MAX_BYTES:
                    continue
                with open(full, "rb") as f:
                    art = artifacts.save(f.read(), os.path.basename(full), "file_change",
                                         task_id=ctx.get("task_id"),
                                         agent_id=ctx.get("agent_id"))
                atts.append({"id": art["id"], "name": art["name"], "size": art["size"]})
            except Exception:
                continue                 # 文件被删了、正被写、读不动：不影响主流程
        if atts:
            step["artifacts"] = atts
        return step

    if t == "reasoning":
        txt = item.get("text") or item.get("summary") or ""
        if not isinstance(txt, str):
            txt = json.dumps(txt, ensure_ascii=False)
        txt = txt.strip()
        if not txt:
            return None
        return {"type": "reasoning", "title": "思考",
                "detail": txt[:_STEP_DETAIL_MAX]}

    if t in ("mcp_tool_call", "tool_call", "function_call"):
        name = item.get("tool") or item.get("name") or "工具"
        server = item.get("server") or ""
        title = f"{server}/{name}" if server else str(name)
        detail = item.get("result")
        if detail is None:
            detail = item.get("arguments")
        if not isinstance(detail, str):
            try:
                detail = json.dumps(detail, ensure_ascii=False, indent=2)
            except Exception:
                detail = str(detail or "")
        step = {"type": "tool", "title": str(title), "detail": detail[:_STEP_DETAIL_MAX]}
        if len(detail) > _STEP_DETAIL_MAX:
            attach = _keep(detail, f"工具结果-{ctx.get('task_id') or 'task'}.txt",
                           "tool_result", ctx)
            if attach:
                step["detail"] += "\n…（完整结果见附件）"
                step["artifact"] = attach
        return step

    return None


class DuplexSession:
    """服务端真正持有会话：写输入、读输出、保持同一 thread。"""

    kind = "duplex"

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = cfg
        self.started = False
        self.json_mode = bool(cfg.get("codex_json", True))
        self.last_error = ""
        # 上一次 run 产出的格式。json 模式下 agent_message 本身就是 markdown，
        # 非 json 模式是终端输出，只能当纯文本。
        self.last_fmt = "markdown" if self.json_mode else "plain"
        # 过程记录（命令 / 文件改动 / 思考），随最终答复一起落进 meta.steps
        self.last_steps: list[dict] = []
        spec = (cfg.get("sessions") or {}).get(agent_id) or {}
        self.thread_id = str(spec.get("id") or "").strip()
        if not self.thread_id:
            saved = _load_state().get(agent_id) or {}
            self.thread_id = str(saved.get("thread_id") or "").strip()
        # 手里已经有 thread id（配置指定或上次落盘）就必须标成 started，
        # 否则 run() 里的 resume 判定永远为假，重启后每次都会开新会话。
        self.started = bool(self.thread_id)

    # ------------------------------------------------------------ 命令拼装
    def _build(self, prompt: str, resume: bool) -> list[str]:
        tpl = list(self.cfg.get("codex_cmd") or DEFAULT_TPL)
        if resume:
            tpl = (list(self.cfg.get("codex_resume_cmd") or [])
                   or self._derive_resume(tpl, self.thread_id)
                   or tpl)
        tpl = self._with_flags(tpl)
        args = _render(tpl, prompt, self.thread_id)
        base, _ = _resolve(args[0])
        return base + args[1:]

    @staticmethod
    def _derive_resume(tpl: list[str], sid: str) -> list[str] | None:
        """把 `codex exec {prompt}` 改写成 `codex exec resume [--last|<id>] {prompt}`。

        注意 codex 没有 `--continue` 这个参数，续会话只有 `exec resume` 一种写法。
        """
        try:
            i = tpl.index("exec")
        except ValueError:
            return None
        rest = [a for a in tpl[i + 1:] if a not in (PROMPT, SESSION)]
        # 没有 thread id 时 --last 会挑「全局最近一条会话」，可能不是房间的，
        # 所以优先用 id；拿不到才退回 --last。
        tail = [sid] if sid else ["--last"]
        return tpl[: i + 1] + ["resume"] + tail + rest + [PROMPT]

    def _with_flags(self, tpl: list[str]) -> list[str]:
        """补上服务端需要的两个参数。

        --json        把输出变成可解析的事件流，最终答案和进度才分得开。
        --skip-git-repo-check
                      房间的工作目录通常是普通文件夹而不是 git 仓库，
                      不加这个 codex 会直接拒绝执行（"Not inside a trusted directory"）。
        """
        extra: list[str] = []
        if self.json_mode and "--json" not in tpl:
            extra.append("--json")
        if self.cfg.get("codex_skip_git_check", True) and "--skip-git-repo-check" not in tpl:
            extra.append("--skip-git-repo-check")
        if not extra:
            return tpl
        anchor = "resume" if "resume" in tpl else "exec"
        return _insert_after(tpl, anchor, extra) or (extra + tpl)

    # ------------------------------------------------------------ 执行
    async def run(self, prompt: str, on_chunk, on_prompt=None) -> tuple[str, bool]:
        """返回 (完整输出, 是否成功)。on_chunk 每读到一行调用一次。"""
        cwd = self.cfg.get("workdir") or os.path.expanduser("~")
        timeout = float(self.cfg.get("timeout") or 900)
        self.last_error = ""

        for attempt in (0, 1):
            resume = self.started and bool(self.cfg.get("codex_resume", True)) and attempt == 0
            cmd = self._build(prompt, resume)
            out_buf: list[str] = []
            err_buf: list[str] = []
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=cwd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError:
                # 工作目录不存在时抛的也是 FileNotFoundError，且报的是 cwd 而不是命令，
                # 必须分开判断，否则会显示「未找到 codex 命令」把人带偏。
                if not os.path.isdir(cwd):
                    return f"[工作目录不存在] {cwd}，改 config.json 的 workdir。", False
                return "[未找到 codex 命令] 请检查 config.json 的 codex_cmd 或 PATH。", False
            except NotADirectoryError:
                return f"[工作目录不存在] {cwd}，改 config.json 的 workdir。", False

            timed_out = False
            try:
                await asyncio.wait_for(
                    self._pump(proc, out_buf, err_buf, on_chunk), timeout=timeout
                )
            except asyncio.TimeoutError:
                timed_out = True
                await self._kill(proc)

            answer = self._answer(out_buf, err_buf)
            if timed_out:
                head = f"[超时 {int(timeout)} 秒，已终止]"
                return (head + ("\n" + answer if answer else "")), False

            if proc.returncode == 0:
                self.started = True
                return answer or "(无输出)", True

            detail = answer or self.last_error or "(无输出)"
            # 只有「续会话本身接不上」才丢掉 id 重来。403 余额不足、网络抖动、
            # 模型报错跟 thread 一点关系都没有，照原样重试只会再失败一次，
            # 还顺手把用户绑好的那个任务给抹了（之前就是这么丢的）。
            if resume and _stale_thread(detail):
                self.started = False
                self.thread_id = ""
                self._remember("")
                continue
            return f"[退出码 {proc.returncode}]\n{detail}", False

        return "(未执行)", False

    async def _pump(self, proc, out_buf: list[str], err_buf: list[str], on_chunk) -> None:
        """同时抽干 stdout / stderr，避免管道写满把子进程堵死。"""

        async def drain_out() -> None:
            assert proc.stdout is not None
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace")
                out_buf.append(line)
                if self.json_mode and on_chunk:
                    note = self._progress(line)
                    if note:
                        await on_chunk(note)

        async def drain_err() -> None:
            assert proc.stderr is not None
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace")
                err_buf.append(line)
                if not self.json_mode and on_chunk:
                    await on_chunk(line)

        await asyncio.gather(drain_out(), drain_err(), proc.wait())

    @staticmethod
    async def _kill(proc) -> None:
        try:
            proc.kill()
        except (ProcessLookupError, AttributeError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:
            pass

    @staticmethod
    def _progress(line: str) -> str:
        """把 JSON 事件折成人能读的一行，推给手机端当实时进度。"""
        line = line.strip()
        if not line.startswith("{"):
            return ""
        try:
            d = json.loads(line)
        except Exception:
            return ""
        kind = d.get("type")
        item = d.get("item") or {}
        if kind == "item.started" and item.get("type") == "command_execution":
            cmd = str(item.get("command") or "").replace("\n", " ")
            return f"$ {cmd[:160]}\n"
        if kind == "item.completed" and item.get("type") == "file_change":
            return "± 文件已修改\n"
        if kind == "error":
            return f"[codex] {str(d.get('message') or '')[:200]}\n"
        if kind == "turn.failed":
            msg = str((d.get("error") or {}).get("message") or "")
            return f"[codex] {msg[:200]}\n"
        return ""

    def _answer(self, out_buf: list[str], err_buf: list[str]) -> str:
        """从事件流里取最终答案；非 json 模式就取 stdout（退回 stderr）。"""
        if not self.json_mode:
            return "".join(out_buf).strip() or "".join(err_buf).strip()
        text, err = self._parse("".join(out_buf))
        raw_err = "".join(err_buf).strip()
        if raw_err:
            t2, e2 = self._parse(raw_err)     # 个别版本把事件写到 stderr
            text = text or t2
            err = err or e2
        # 关键：err_buf 为空时不能再解析一次，否则 last_error 会被冲成空字符串，
        # 真实的失败原因（余额不足 / 模型无权限）就变成一句「(无输出)」。
        self.last_error = err
        return text

    def _parse(self, raw: str) -> tuple[str, str]:
        """返回 (最终答复, 最后一条错误)。顺带记住 thread id 和过程步骤。

        只收 agent_message 会把「它到底干了什么」整段丢掉——用户看到的
        就只有一句结论，中间跑的测试、改的文件全没了。所以除正文外的
        item 都折成 steps 收起来，交给前端折叠展示。
        """
        msgs: list[str] = []
        err = ""
        steps: list[dict] = []
        # 产物要能追到「谁、哪条任务」，这两个值由 server 在派活前写到 session 上。
        # 没有也不报错——测试里直接 new 一个 session 跑是很常见的事。
        ctx = {
            "task_id": getattr(self, "task_id", ""),
            "agent_id": getattr(self, "agent_id", ""),
            "workdir": (self.cfg or {}).get("workdir") or "",
        }
        for line in raw.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            kind = d.get("type")
            if kind == "thread.started":
                tid = str(d.get("thread_id") or "").strip()
                if tid and tid != self.thread_id:
                    self.thread_id = tid
                    self._remember(tid)
            elif kind == "item.completed":
                item = d.get("item") or {}
                if item.get("type") == "agent_message":
                    chunk = (item.get("text") or "").strip()
                    if chunk:
                        msgs.append(chunk)
                elif item.get("type") == "error":
                    err = (item.get("message") or "").strip() or err
                else:
                    st = _step_of(item, ctx)
                    if st:
                        steps.append(st)
            elif kind == "turn.failed":
                err = str((d.get("error") or {}).get("message") or err)
            elif kind == "error":
                err = str(d.get("message") or err)
        self.last_error = err
        self.last_steps = steps
        return "\n\n".join(msgs).strip(), err

    def _remember(self, tid: str) -> None:
        state = _load_state()
        state[self.agent_id] = {"thread_id": tid}
        _save_state(state)


class CodexAppServerSession:
    """走 app-server 双向 JSON-RPC 的 Codex 通道。

    存在的唯一理由：选择题（request_user_input）只有这条通道答得了。
    queue 能投任务但答不了题，exec 能看事件但没法回话，桌面版又不给 CDP。
    其余行为（正文、步骤、超时）都沿用现有约定，上层不用知道区别。
    """

    kind = "duplex"

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = cfg
        self.last_fmt = "markdown"
        self.last_steps: list[dict] = []
        self.last_error = ""
        self._sess = None

    def _ensure(self):
        if self._sess is None:
            import codex_app_server
            self._sess = codex_app_server.CodexAppServer(self.agent_id, self.cfg)
        return self._sess

    async def run(self, prompt: str, on_chunk=None, on_prompt=None) -> tuple[str, bool]:
        sess = self._ensure()
        # 任务号要带进 app-server，命令/文件步骤才能挂到这条任务上
        sess.task_id = getattr(self, "task_id", "")
        text, ok = await sess.run(prompt, on_chunk, on_prompt)
        self.last_steps = list(getattr(sess, "last_steps", []) or [])
        self.last_fmt = "markdown" if ok else "plain"
        self.last_error = "" if ok else text
        return text, ok

    async def close(self) -> None:
        if self._sess is not None:
            await self._sess.close()
            self._sess = None


class CodexQueueSession:
    """投递式通道：把消息塞进 codex 那个活着的会话，再从 rollout 把回复读回来。

    和 DuplexSession 的差别只在「怎么送、怎么收」：

        exec   —— 自己起进程，stdout 就是回复。干净，但消息不进宿主会话。
        queue  —— `codex queue` 投进 queue_1.sqlite，由 app-server 跑，
                  回复落在 rollout jsonl 里，我们盯着文件尾巴读。

    好处是：手机上说的和你在桌面/终端里看到的是同一个会话（这正是要它的理由）。
    代价有两条，都是真的：
      * 需要 codex 的 app-server 活着。桌面版开着就自带；没开的话服务端试着
        `daemon start`，起不来就直接说清楚，不去硬投。
      * 「说完了」只能靠 rollout 里的 task_complete 判定，没有退出码。

    第一条消息没有 thread 可续（queue 会拒收：no rollout found for thread id），
    仍然走 exec 建一条会话。这是取舍，不是漏了。
    """

    kind = "duplex"

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = cfg
        self.json_mode = bool(cfg.get("codex_json", True))
        self.last_fmt = "markdown"
        self.last_steps: list[dict] = []
        self.last_error = ""
        self._exec = DuplexSession(agent_id, cfg)     # 首条消息借它建会话
        self.thread_id = self._exec.thread_id
        self.started = bool(self.thread_id)
        self._daemon = ""                             # "" 没查过 / "ok" / 失败原因

    # ------------------------------------------------------------ 外部命令
    def _exe(self) -> str:
        tpl = self.cfg.get("codex_cmd") or DEFAULT_TPL
        return str(tpl[0])

    async def _spawn(self, cmd: list[str], timeout: float) -> tuple[int, str, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (FileNotFoundError, NotADirectoryError):
            return 127, "", f"找不到 {cmd[0]}，检查 config.json 的 codex_cmd"
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return 124, "", f"{cmd[0]} 子命令超时（{int(timeout)} 秒）"
        return (proc.returncode or 0,
                out.decode("utf-8", "replace"),
                err.decode("utf-8", "replace"))

    async def _daemon_ok(self) -> tuple[bool, str]:
        """确认 app-server 活着，不在就试着拉起来。"""
        if self._daemon == "ok":
            return True, ""
        if self._daemon:
            return False, self._daemon
        exe = self._exe()

        def _fine(out: str, err: str) -> bool:
            return "Error:" not in (out + err) and '"' in (out + err)

        rc, out, err = await self._spawn([exe, "app-server", "daemon", "version"], 20)
        if rc == 0 and _fine(out, err):
            self._daemon = "ok"
            return True, ""
        # 桌面版开着的时候这步是幂等的；没开着就由我们把 daemon 拉起来。
        await self._spawn([exe, "app-server", "daemon", "start"], 90)
        rc, out, err = await self._spawn([exe, "app-server", "daemon", "version"], 20)
        if rc == 0 and _fine(out, err):
            self._daemon = "ok"
            return True, ""
        lines = [x.strip() for x in (err or out or "").splitlines() if x.strip()]
        self._daemon = (lines[-1] if lines else "app-server 起不来")[:240]
        return False, self._daemon

    def _queue_cmd(self, prompt: str) -> list[str]:
        tpl = list(self.cfg.get("codex_queue_cmd") or [])
        if not tpl:
            tpl = [self._exe(), "queue", "--thread", SESSION,
                   "--message", PROMPT, "--resume"]
        args = _render(tpl, prompt, self.thread_id)
        base, _ = _resolve(args[0])
        return base + args[1:]

    def _adopt(self) -> None:
        """从 exec 那一路把 thread id 接过来。"""
        self.thread_id = self._exec.thread_id
        self.started = self._exec.started
        self.last_error = self._exec.last_error

    def _diagnose(self, thread_id: str) -> str:
        """「投了没反应」的时候，把能查的都查一遍，一次说清。

        三种情况在界面上长得一模一样（都是没回复），但原因完全不同：
          * 还挂在队列里      → 没有进程接手（daemon 死了 / 桌面版没开）
          * 队列空了却没动    → 有人取走了但没写 rollout，多半是被锁挡住
          * 锁在桌面版手里    → 那条会话正被 Codex 桌面版占着
        不查这三样，用户只能看到「执行中」然后干等。
        """
        lines = []
        left = rollout.pending(thread_id)
        if left:
            lines.append(f"• 消息还挂在 codex 队列里（{left} 条），没有进程接手")
        elif rollout.find(thread_id):
            lines.append("• 队列已经空了，但那条会话的文件没长——多半是写入被挡住了")
        owner = rollout.lock_owner(thread_id)
        if owner:
            lines.append(f"• 这条会话的写锁在「{owner}」手里")
        if not lines:
            return ""
        if owner == "Codex 桌面版":
            lines.append("  → 在 Codex 桌面版里把这条会话切走（点回项目列表）再发一次最稳。")
        elif left:
            lines.append("  → 确认 Codex 桌面版开着，或在面板点「自检」看 app-server 状态。")
        return "\n".join(lines)

    # ------------------------------------------------------------ 执行
    async def run(self, prompt: str, on_chunk=None, on_prompt=None) -> tuple[str, bool]:
        """返回 (完整输出, 是否成功)。on_chunk 收到的是增量，不是全量。"""
        timeout = float(self.cfg.get("timeout") or 900)
        pick = float(self.cfg.get("codex_queue_pick_timeout") or 45)
        every = float(self.cfg.get("codex_queue_poll") or 0.6)
        self.last_error = ""

        if not self.thread_id:
            text, ok = await self._exec.run(prompt, on_chunk, on_prompt)
            self._adopt()
            return text, ok

        ok, why = await self._daemon_ok()
        if not ok:
            return (f"[投递失败] codex 的 app-server 没起来：{why}\n"
                    f"投递式通道要求那条会话是活的——打开 Codex 桌面版，"
                    f"或者在面板把 codex 切回「双工（exec）」。"), False

        tail = rollout.Tail(self.thread_id)
        if not tail.mark():
            # 会话文件被归档/清理了，手里这个 id 已经指不到东西，退回去建新的
            self.thread_id = ""
            self.started = False
            self._exec.thread_id = ""
            self._exec.started = False
            text, ok = await self._exec.run(prompt, on_chunk, on_prompt)
            self._adopt()
            if ok:
                return text + "\n\n（原来那条会话的文件不在了，这是在一条新会话上跑的）", ok
            return text, ok

        # 上次投递如果没人接手，那条会一直躺在队列里；这次一投就会连着跑，
        # 用户会看到自己没发过的话被翻出来执行。清干净再投，是服务端的活。
        stale = rollout.drop_pending(self.thread_id)

        rc, out, err = await self._spawn(self._queue_cmd(prompt), 60)
        blob = (out + err).strip()
        if rc != 0 or "failed to queue" in blob.lower():
            return f"[投递失败] {blob or f'codex queue 退出码 {rc}'}", False

        turn = rollout.Turn()
        sent = ""
        begin = time.time()
        nudged = False
        while True:
            await asyncio.sleep(every)
            turn.feed(tail.poll())
            cur = turn.text
            if cur and len(cur) > len(sent):
                if on_chunk:
                    ret = on_chunk(cur[len(sent):])
                    if asyncio.iscoroutine(ret):
                        await ret
                sent = cur
            if turn.done:
                break
            now = time.time()
            # 排队超过一小会儿还没人动手，先提醒一句，别让人对着空屏猜。
            # 这不是失败：桌面版可能正在切会话，或者 daemon 刚起来在读队列。
            if (not nudged and not turn.started
                    and now - begin > float(self.cfg.get("codex_queue_nudge") or 12)):
                nudged = True
                if on_chunk:
                    ret = on_chunk(
                        "\n\n_（消息已经排进 Codex 队列，正在等它接手…）_\n\n")
                    if asyncio.iscoroutine(ret):
                        await ret
            if not turn.started and now - begin > pick:
                self.last_error = "投递后没有会话接手"
                diag = self._diagnose(self.thread_id)
                return ("[没人接单] 消息已经排进队列，但 "
                        f"{int(pick)} 秒内没有会话接手。"
                        + ("\n\n" + diag if diag else "")
                        + "\n\n投递式通道要求 app-server 活着。打开 Codex 桌面版，"
                          "或把 codex 切回「双工（exec）」——那条更稳，只是消息不进宿主会话。"), False
            if now - begin > timeout:
                self.last_error = "rollout 里等不到 task_complete"
                return (f"[超时 {int(timeout)} 秒]" + ("\n" + cur if cur else "")
                        + "\n\n" + self._diagnose(self.thread_id)).strip(), False

        self.started = True
        if turn.error:
            self.last_error = turn.error
            return (turn.text + f"\n\n[codex 报错] {turn.error}").strip(), False
        text = turn.text or "(无输出)"
        if stale:
            text += f"\n\n_（已清掉上次遗留在队列里的 {stale} 条，避免重复执行）_"
        return text, True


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

    async def run(self, prompt: str, on_chunk, on_prompt=None) -> tuple[str, bool]:
        for attempt in (0, 1):
            try:
                await self.ensure()
                text = await self._driver.ask(prompt, on_chunk, on_prompt)
                # 驱动自己知道这次是 markdown 还是纯文本（抽取失败会退回去），
                # 上层据此给消息打 fmt，别让前端靠猜
                self.last_fmt = getattr(self._driver, "last_fmt", "plain")
                # 空回复不再静默变成「(无输出)」：那句话看起来像 agent 在敷衍，
                # 实际上什么都没读到。把驱动的诊断带上，用户和排查的人立刻知道
                # 是没发出去、还是 reply 选择器圈错了区域。
                if not text or not text.strip():
                    diag = getattr(self._driver, "diag", None)
                    why = diag() if callable(diag) else "驱动没有返回任何内容"
                    return f"[没有读到回复] {why}", False
                return text, True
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


# ---------------------------------------------------------------- Antigravity
# Antigravity（VS Code 系 Electron）没法事后开调试端口：`--remote-debugging-port`
# 只认启动命令行，进程跑起来以后再想接 CDP，只能杀掉重开。但它的
# language_server 自己就是 agent 后端，并且在本地开了一个 HTTP 接口：
#
#   ~/.gemini/antigravity/daemon/hub_<pid>.json   →  {pid, httpPort, csrfToken}
#   POST /exa.language_server_pb.LanguageServerService/SendUserCascadeMessage
#   POST /exa.language_server_pb.LanguageServerService/GetCascadeTrajectorySteps
#
# 于是「接管」变成纯投递：桌面版开着 → 接口就在 → 把话塞进正在用的那条会话。
# 端口每次启动都重新随机，所以只能现读文件，不能写进 config 缓存。
HUB_DIR = os.environ.get("ANTIGRAVITY_DAEMON_DIR") or os.path.join(
    os.path.expanduser("~"), ".gemini", "antigravity", "daemon")
HUB_LS = "exa.language_server_pb.LanguageServerService/"
HUB_CONV = "product.v1.ConversationService/"
_HUB_CACHE: list = [0.0, None]

# 「它要你选」在 Antigravity 里不是弹窗，而是轨迹里一条停在 WAITING 的步。
# 不认这一步，hub 通道遇到提问只会一路等到 timeout，手机上什么也看不到——
# 而人是被卡在电脑前的。三种 WAITING 都算「还没答」：QUEUED/PENDING 是排队的那一瞬。
CORTEX_ASK_STEP = "CORTEX_STEP_TYPE_ASK_QUESTION"
CORTEX_WAITING = ("CORTEX_STEP_STATUS_WAITING", "CORTEX_STEP_STATUS_PENDING",
                  "CORTEX_STEP_STATUS_QUEUED")


def hub_endpoint() -> tuple[str, str] | None:
    """当前活着的 Antigravity 接口地址和 CSRF token；没开就 None。

    面板一次刷新会连着问好几次「走哪条通道」，每次都去 stat 文件 + 探 pid 太浪费，
    所以缓存几秒。缓存过期后文件没了自然就查不到了，不会一直骗人。
    """
    now = time.time()
    if _HUB_CACHE[0] and now - _HUB_CACHE[0] < 3:
        return _HUB_CACHE[1]
    _HUB_CACHE[0], _HUB_CACHE[1] = now, _find_hub()
    return _HUB_CACHE[1]


def _find_hub() -> tuple[str, str] | None:
    try:
        files = sorted(glob.glob(os.path.join(HUB_DIR, "hub_*.json")),
                       key=os.path.getmtime, reverse=True)
    except OSError:
        return None
    for path in files:
        try:
            with open(path, encoding="utf-8") as f:
                info = json.load(f)
        except (OSError, ValueError):
            continue
        port = info.get("httpPort")
        token = str(info.get("csrfToken") or "")
        pid = info.get("pid")
        if not port or not token:
            continue
        if pid:
            try:
                os.kill(int(pid), 0)
            except (OSError, ValueError):
                # 进程没了但 json 还在：这种残留会指到一个已经关掉的端口
                continue
        return f"127.0.0.1:{int(port)}", token
    return None


def hub_rpc(path: str, payload: dict, timeout: float = 20) -> dict:
    """打一次 hub 的 Connect 接口。同步，异步调用方用 to_thread 包住。

    这里不走 hub_endpoint() 的缓存：真正要发消息时，端口是不是刚才那个
    必须现查——投到一个已经关掉的端口，症状是「发出去了但没反应」。
    """
    ep = _find_hub()
    if not ep:
        raise RuntimeError("没找到 Antigravity 的 daemon（桌面版没开？）")
    addr, token = ep
    req = urllib.request.Request(
        "http://" + addr + "/" + path,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json",
                 "x-codeium-csrf-token": token,
                 "x-antigravity-csrf-token": token},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as exc:
        # Connect 把原因放在 JSON body 里，只报 HTTP 码等于没说
        try:
            msg = json.loads(exc.read() or b"{}").get("message") or ""
        except ValueError:
            msg = ""
        raise RuntimeError((msg or f"HTTP {exc.code}").replace("invalid_argument: ", "")) from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"连不上 {addr}（{exc.reason}）") from None
    return json.loads(raw or b"{}")


def hub_conversations() -> list[dict]:
    """面板下拉用：现在开着的会话（标题 + 运行状态）。"""
    data = hub_rpc(HUB_CONV + "ListConversations", {}, timeout=15)
    out = []
    for c in data.get("conversations") or []:
        st = c.get("state") or {}
        out.append({
            "id": c.get("id") or "",
            "title": (c.get("annotations") or {}).get("title") or "",
            "summary": st.get("summary") or "",
            "run": st.get("runState") or "",
            "updated": st.get("updateTime") or "",
        })
    return out


class AntigravityHubSession:
    """投递式：把话塞进 Antigravity 正在用的那条会话，再从 steps 里读回复。

    和 CodexQueueSession 一个思路（不新开进程、消息就落在宿主会话里），
    区别是通道是官方 HTTP 接口：不用等 daemon 接手，也不用盯 rollout 文件，
    请求和响应都是 JSON，还能顺手把「还在跑 / 跑完了」问清楚。
    """

    kind = "duplex"

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = cfg
        spec = (cfg.get("sessions") or {}).get(agent_id) or {}
        self.cascade_id = str(spec.get("id") or "").strip()
        self.last_error = ""
        self.last_fmt = "markdown"
        self.started = bool(self.cascade_id)

    # ------------------------------------------------------------ 接口
    async def _rpc(self, path: str, payload: dict, timeout: float = 20) -> dict:
        return await asyncio.to_thread(hub_rpc, path, payload, timeout)

    async def _steps(self, offset: int) -> list[dict]:
        d = await self._rpc(HUB_LS + "GetCascadeTrajectorySteps",
                            {"cascadeId": self.cascade_id,
                             "trajectoryVerbosity": 1,
                             "stepOffset": max(0, int(offset))}, timeout=40)
        return d.get("steps") or []

    async def _run_state(self) -> str:
        d = await self._rpc(HUB_CONV + "ListConversations", {}, timeout=15)
        for c in d.get("conversations") or []:
            if c.get("id") == self.cascade_id:
                return str((c.get("state") or {}).get("runState") or "")
        return ""

    @staticmethod
    def _text_of(step: dict) -> str:
        return str((step.get("plannerResponse") or {}).get("response") or "").strip()

    # ------------------------------------------------------------ 提问 / 审批
    @staticmethod
    def _questions_of(step: dict) -> list[dict]:
        """把一条提问步里的题面摊平成统一结构。

        两个来源：等待态的 `askQuestion.questions`（服务端已经给选项编了 id），
        以及 `metadata.toolCall.argumentsJson`（模型原始入参，选项只有文字）。
        后者是兜底——旧版本步里没有 askQuestion 字段时靠它，别在两处写两套口径。
        """
        holder = step.get("askQuestion") or {}
        if not holder:
            holder = (step.get("requestedInteraction") or {}).get("askQuestion") or {}
        raw = list(holder.get("questions") or [])
        if not raw:
            blob = ((step.get("metadata") or {}).get("toolCall") or {}).get("argumentsJson") or ""
            try:
                raw = list((json.loads(blob) or {}).get("questions") or [])
            except (TypeError, ValueError):
                raw = []
        out = []
        for q in raw:
            if not isinstance(q, dict):
                continue
            opts = []
            for i, o in enumerate(q.get("options") or []):
                if isinstance(o, dict):
                    opts.append({"id": str(o.get("id") or i + 1),
                                 "text": str(o.get("text") or o.get("label") or "")})
                else:
                    opts.append({"id": str(i + 1), "text": str(o)})
            out.append({"question": str(q.get("question") or ""),
                        "multiSelect": bool(q.get("isMultiSelect") or q.get("is_multi_select")),
                        "options": opts})
        return out

    @staticmethod
    def _pick(answer, count: int) -> tuple[list[int], str, bool]:
        """把 on_prompt 的三种返回（整数 / dict / 跳过）统一成 (序号, 自定义, 是否跳过)。"""
        if isinstance(answer, dict):
            raw = answer.get("choices")
            if raw is None and "choice" in answer:
                raw = [answer["choice"]]
            picks = [int(c) for c in (raw or [])
                     if isinstance(c, int) and 0 <= c < count]
            return picks, str(answer.get("custom") or "").strip(), bool(answer.get("dismiss"))
        if isinstance(answer, int) and 0 <= answer < count:
            return [answer], "", False
        return [], "", True

    async def _handle_cascade_interaction(self, traj: str, index: int,
                                          field: str, body: dict) -> None:
        """把一次用户交互回写给 Antigravity。

        载荷是照 language_server 的 proto 拼的：CascadeUserInteraction 用轨迹 id +
        步序号定位「哪一题」，oneof 里放 askQuestion / permission / runCommand。
        """
        await self._rpc(HUB_LS + "HandleCascadeUserInteraction",
                        {"cascadeId": self.cascade_id,
                         "interaction": {"trajectoryId": traj,
                                         "stepIndex": int(index),
                                         field: body}},
                        timeout=30)

    async def _answer_waiting(self, step: dict, index: int,
                              on_prompt, on_chunk=None) -> bool:
        """一步停在 WAITING：把题面交给手机，拿回答案再回写。返回是否真的答了。"""
        if not on_prompt:
            return False
        meta = step.get("metadata") or {}
        traj = str((meta.get("sourceTrajectoryStepInfo") or {}).get("trajectoryId") or "")

        # ① 选择题：一问一答（多问就依次问，最后一次性回写）
        if step.get("type") == CORTEX_ASK_STEP:
            questions = self._questions_of(step)
            if not questions:
                return False
            responses = []
            stop = False
            for q in questions:
                opts = q.get("options") or []
                labels = [o["text"] for o in opts]
                ids = [o["id"] for o in opts]
                if stop:
                    # 前面已经跳过：后面几题直接标 skipped，别连着弹卡片烦人
                    picks, custom, dismissed = [], "", True
                else:
                    spec = {"options": [{"label": t, "description": ""} for t in labels],
                            "multiSelect": q["multiSelect"],
                            "allowCustomAnswer": True, "dismissible": True}
                    answer = await on_prompt(q["question"] or "（它想问你一件事）",
                                             labels, spec)
                    picks, custom, dismissed = self._pick(answer, len(labels))
                    if dismissed:
                        stop = True
                resp = {"question": q["question"],
                        "selectedOptionIds": [ids[i] for i in picks],
                        "skipped": bool(dismissed)}
                if custom:
                    resp["writeInResponse"] = custom
                responses.append(resp)
            await self._handle_cascade_interaction(
                traj, index, "askQuestion", {"responses": responses})
            if on_chunk:
                ret = on_chunk("_（答案已回给 Antigravity，它接着往下做）_")
                if asyncio.iscoroutine(ret):
                    await ret
            return True

        # ② 权限：它想动一个需要点头的动作（命令 / 写盘 / 联网）
        req = step.get("requestedInteraction") or {}
        perm = req.get("permission")
        if isinstance(perm, dict):
            res = perm.get("resource") or {}
            what = (str(perm.get("actionDescription") or "").strip()
                    or f"{res.get('action','')} {res.get('target','')}".strip()
                    or "它想执行一个需要你点头的操作")
            reason = str(perm.get("reason") or "").strip()
            body = f"{what}\n\n{reason}".strip()
            answer = await on_prompt(body, ["允许", "拒绝"],
                                     {"options": [{"label": "允许", "description": "只这一次"},
                                                  {"label": "拒绝", "description": "不让它做"}],
                                      "multiSelect": False, "allowCustomAnswer": False,
                                      "dismissible": False})
            picks, _custom, _d = self._pick(answer, 2)
            allow = bool(picks) and picks[0] == 0
            await self._handle_cascade_interaction(
                traj, index, "permission",
                {"allow": allow, "scope": "PERMISSION_SCOPE_ONCE"})
            if on_chunk:
                ret = on_chunk("_（已答复：%s）_" % ("允许" if allow else "拒绝"))
                if asyncio.iscoroutine(ret):
                    await ret
            return True

        # ③ 跑命令确认（部分策略下每条命令都问一次）
        run = req.get("runCommand")
        if isinstance(run, dict):
            line = str(run.get("proposedCommandLine")
                       or (step.get("runCommand") or {}).get("commandLine") or "").strip()
            answer = await on_prompt(line or "它想跑一条命令",
                                     ["执行", "不要执行"],
                                     {"options": [{"label": "执行", "description": ""},
                                                  {"label": "不要执行", "description": ""}],
                                      "multiSelect": False, "allowCustomAnswer": False,
                                      "dismissible": False})
            picks, _custom, _d = self._pick(answer, 2)
            ok = bool(picks) and picks[0] == 0
            await self._handle_cascade_interaction(
                traj, index, "runCommand",
                {"confirm": ok, "submittedCommandLine": line})
            if on_chunk:
                ret = on_chunk("_（已答复：%s）_" % ("执行" if ok else "不要执行"))
                if asyncio.iscoroutine(ret):
                    await ret
            return True

        return False

    # ------------------------------------------------------------ 执行
    async def run(self, prompt: str, on_chunk=None, on_prompt=None) -> tuple[str, bool]:
        self.last_error = ""
        timeout = float(self.cfg.get("timeout") or 900)
        every = float(self.cfg.get("agy_poll") or 1.5)

        if not self.cascade_id:
            return ("[没绑定会话] 先给 Antigravity 选一条会话——投递得知道投给哪条。"
                    "\n在面板的成员卡里选，选完不用重启 Antigravity。"), False

        try:
            # 先量一下现在有多少步，后面才知道哪几步是这次新长出来的
            start = len(await self._steps(0))
        except RuntimeError as exc:
            return (f"[Antigravity 不在线] {exc}\n"
                    "这条通道只要求桌面版开着。开着的时候不用重启、也不用加 "
                    "--remote-debugging-port。"), False

        try:
            await self._rpc(HUB_LS + "SendUserCascadeMessage",
                            {"cascadeId": self.cascade_id,
                             "items": [{"text": prompt}], "media": []},
                            timeout=60)
        except RuntimeError as exc:
            self.last_error = str(exc)
            return (f"[投递失败] {exc}\n"
                    "「conversation not found」说明那条会话被删了，重新选一条即可。"), False

        if on_chunk:
            ret = on_chunk("\n\n_（已投进 Antigravity 的会话，等它回…）_\n\n")
            if asyncio.iscoroutine(ret):
                await ret

        begin = time.time()
        seen = start
        answer = ""
        # 正文按「步号 → 该步最新正文」攒着，最后按步号拼起来。
        # 不能只留最后一步：一轮回复常被拆成好几段 PLANNER_RESPONSE（先讲结论、
        # 去调个工具、回来再补一段），只留最后一段，前面说的整段就没了。
        # 也不能按字符串追加：同一步在流式过程中会反复读到「变长的新版本」，
        # 原样追加会把同一句话叠好几遍。
        chunks: dict[int, str] = {}
        idle_since = 0.0     # 从哪一刻起 runState 就不在跑了
        # 非运行状态要持续这么久才算「真说完了」。设小了就会在半截处收工，
        # 设大了只是慢一点收工（正文已经在了，用户看着一样）。
        settle = float(self.cfg.get("agy_settle") or 3.0)
        nudged = False
        # 已经问过人的步序号：同一题只弹一次，答不回去（服务端报错）也不再重复弹
        asked: set[int] = set()
        while True:
            await asyncio.sleep(every)
            offset = max(0, seen - 2)
            try:
                tail = await self._steps(offset)
                state = await self._run_state()
            except RuntimeError as exc:
                self.last_error = str(exc)
                return f"[读回复失败] {exc}", False

            # 停在 WAITING 的步就是「它要你选」。先答完再读正文：这时候还没有正文。
            for i, s in enumerate(tail):
                gidx = offset + i
                if gidx < seen or gidx in asked:
                    continue
                if s.get("status") not in CORTEX_WAITING:
                    continue
                asked.add(gidx)
                try:
                    done = await self._answer_waiting(s, gidx, on_prompt, on_chunk)
                except RuntimeError as exc:
                    # 答不回去不能把整条任务判死：它那边还停在等，人在桌面上还能答
                    self.last_error = str(exc)
                    done = False
                if done:
                    # 人思考的时间不该算进超时，答完把计时和「还在想」的提示都重置
                    begin, nudged = time.time(), True
                    idle_since = 0.0

            for i, s in enumerate(tail):
                gidx = offset + i
                # 投递之前就存在的步属于上一轮对话，不能混进这次答复
                if gidx < start:
                    continue
                if s.get("type") != "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                    continue
                if s.get("status") == "CORTEX_STEP_STATUS_ERROR":
                    self.last_error = "Antigravity 这一步报错"
                    continue
                txt = self._text_of(s)
                if txt:
                    chunks[gidx] = txt              # 同一步覆盖成最新版本
            if chunks:
                answer = "\n\n".join(chunks[k] for k in sorted(chunks))
            total = offset + len(tail)
            if total > seen:
                seen = total

            # 只有「不在跑」持续够久才算说完。看到一次 IDLE 就收工是不够的：
            # Antigravity 在一轮里换段、或者转去调工具时，runState 会短暂闪一下
            # IDLE/WAITING，那一瞬间正文只写到一半——12-10 那几条断在
            # "直接从 `2.1" 就是这么来的。一旦它又回到 RUNNING，计时清零。
            if state == "RUN_STATE_RUNNING":
                idle_since = 0.0
            else:
                if not idle_since:
                    idle_since = time.time()
                if answer and time.time() - idle_since >= settle:
                    return answer, True

            now = time.time()
            if not nudged and now - begin > float(self.cfg.get("agy_nudge") or 25):
                nudged = True
                if on_chunk:
                    ret = on_chunk("_（消息已送达，它还在想…）_")
                    if asyncio.iscoroutine(ret):
                        await ret
            if now - begin > timeout:
                self.last_error = "等不到 Antigravity 的回复"
                return (f"[超时 {int(timeout)} 秒]" + ("\n\n" + answer if answer else "")
                        + "\n\n它可能还在跑：桌面版窗口里看得到进度。"), False


class CooperativeSession:
    """服务端只投递任务；会话自己通过 MCP 来取，干完自己回信。"""

    kind = "cooperative"

    def __init__(self, agent_id: str, cfg: dict):
        self.agent_id = agent_id
        self.cfg = cfg

    async def run(self, prompt: str, on_chunk, on_prompt=None) -> tuple[str, bool]:
        # 真正的执行发生在对方会话里，这里不产生输出
        return "", True


# 配置里没写 session_mode 时的兜底。Codex 没有入站接口，它自己不会来 room_pull，
# 按协作式处理等于把任务投进队列再没人取——旧配置（没有 codex 这一项）就会卡死。
DEFAULT_MODE = {"codex": "duplex"}

# Codex 只有一条能答审批的路：app-server。queue 是单向投递（话进得去、答案
# 出不来），它不该被当成「可选通道」——那是静默失效。能不能跑起来由
# codex_app_server.verify 在接管/派活时真起一次判定，当场报错。
CODEX_MODES = ("app-server",)

# Antigravity 能走的通道：
#   hub          —— 它自己 language_server 的本地接口，开着就能投，不重启
#   cooperative  —— 走 MCP（room_pull / room_say），要它自己来取
#   cdp          —— 直控界面，但必须带 --remote-debugging-port 重开才拿得到端口
ANTIGRAVITY_MODES = ("hub", "cooperative", "cdp")


def mode_of(agent_id: str, cfg: dict) -> str:
    """某成员当前的通道。面板展示和真正派活必须用同一个判断，否则会对着假状态排查。"""
    mode = (cfg.get("session_mode") or {}).get(agent_id) or DEFAULT_MODE.get(agent_id, "cooperative")
    # Codex 恒走 app-server，不再问「能不能」。
    #
    # queue 是单向投递：话塞得进去，答案出不来，它停下来问「放行吗」时我们
    # 只能等到超时。也就是说它不是「另一种通道」，是「缺了审批的降级」。
    # 所以这里直接给 app-server；真起不来会在接管和派活时当场报错，而不是
    # 悄悄换一条答不了审批的管子——那种失败用户要等一小时才发现。
    # AGENTROOM_CODEX_CHANNEL=queue 只留给自测和诊断强制指定。
    if agent_id == "codex":
        force = (os.environ.get("AGENTROOM_CODEX_CHANNEL") or "").strip().lower()
        if force in ("queue", "cooperative", "duplex"):
            return "queue"
        return "app-server"
    # Antigravity 的三条路各有前提，这里按「现在真的能用哪条」判，而不是照抄配置：
    #
    #   hub         接口在（桌面版开着）+ 手里有会话 → 直接投，不用重启
    #   cdp         要杀掉应用、带 --remote-debugging-port 重开才拿得到端口。
    #               只有 hub 彻底不可用（应用没开 / 老版本没这个接口）时才值得走，
    #               否则为了一个通道去中断用户手上的活（启动器拉起来的还得重来一遍）
    #   cooperative 没绑会话就没法投；退回队列等人工接手，别把任务直接判失败
    if agent_id == "antigravity" and mode in ("cdp", "cooperative"):
        spec = (cfg.get("sessions") or {}).get(agent_id) or {}
        bound = str(spec.get("id") or "").strip()
        hub_ok = hub_endpoint() is not None
        if hub_ok and bound:
            return "hub"
        if mode == "cdp":
            return "cdp" if not hub_ok else "cooperative"
        return mode
    return mode


def build(agent_id: str, cfg: dict):
    mode = mode_of(agent_id, cfg)
    if mode == "cdp":
        sess = CDPSession(agent_id, cfg)
    elif mode == "app-server":
        sess = CodexAppServerSession(agent_id, cfg)
    elif mode == "hub":
        sess = AntigravityHubSession(agent_id, cfg)
    elif mode == "queue":
        sess = CodexQueueSession(agent_id, cfg)
    elif mode == "duplex":
        sess = DuplexSession(agent_id, cfg)
    else:
        sess = CooperativeSession(agent_id, cfg)
    # kind 是「派活方式」的语义（cdp 也是服务端推，所以 kind 仍是 duplex），
    # mode 才是面板要展示的通道名。两个混用会出现「表格写双工、详情写 CDP」
    # 这种自相矛盾的界面，排查时最容易被带偏。
    sess.mode = mode
    return sess
