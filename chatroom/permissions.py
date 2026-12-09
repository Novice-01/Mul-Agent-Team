"""权限模式：agent 要动文件/跑命令之前，决定是否先问人。

参考 t3code 的四档模式，但落到 AgentRoom 的现实：这里没有 provider 自己的
权限协议，只有服务端派活前对 prompt 的危险扫描 + agent 主动抛出的 ask 问题。
所以模式管两件事：

  1. 危险指令拦截：supervised/auto 拦；auto_edits 只拦命令不拦纯文件编辑；
     full 全放行。
  2. ask 问题：agent 自己问的（含子 agent），一律照旧发到房间——权限模式
     从不阻止 agent 问澄清问题，这是 t3code 里明确的边界。

审批请求做成一种消息 kind='approval'：批准/拒绝都走 /api/approve，
用一次性 Future 唤醒派发协程。子 agent 的请求带 agent 名字，在父会话里
就能批，不用切线程。
"""
from __future__ import annotations

import re
from typing import Iterable

# 四档，从严到松
MODES = ("supervised", "auto_edits", "auto", "full")
DEFAULT_MODE = "supervised"

# 文件编辑类：改代码、写配置、盯住某个文件，但不含删库/发包这种破坏性命令
# 两种语序都要认：「修改 main.py」和「把 main.py 里的常量改掉」——后者动词在后面。
_EDIT = re.compile(
    r"(edit|write|修改|编辑|新建|创建|添加|改动|改写|改成|改掉|调整)"
    r".{0,40}(file|文件|代码|config|配置|src|main\.py|\.py|\.js|\.kt|\.json)"
    r"|(file|文件|代码|config|配置|main\.py|\.py|\.js|\.kt|\.json).{0,40}"
    r"(edit|write|修改|编辑|新建|创建|改动|改写|改成|改掉|调整)",
    re.IGNORECASE,
)
# 命令/危险动作：必须拦的那一类
_COMMAND = re.compile(
    r"(rm\s+-rf|del\s+/[fq]|git\s+push|git\s+reset\s+--hard|drop\s+table|"
    r"rmtree|shutil\.rmtree|format\s+[c-z]:|删除|卸载|覆盖安装|强推|回滚|"
    r"deploy|发布|上线|重装|格式化)",
    re.IGNORECASE,
)
# git push 即便在非 full 模式下也每次都问，且不能「总是允许」——t3code 的
# push hook 规则就是这么定的：hook 每次执行都可能不一样，没有一劳永逸的许可。
_PUSH = re.compile(r"\bgit\s+push\b|^push\b", re.IGNORECASE)


def normalize(mode: str | None) -> str:
    m = (mode or "").strip().lower()
    return m if m in MODES else DEFAULT_MODE


def for_agent(cfg: dict, agent_id: str) -> str:
    """按 agent 取模式。老配置没有这个字段时退到全局 require_approval。"""
    per = (cfg.get("permission_modes") or {}).get(agent_id)
    if per:
        return normalize(per)
    if cfg.get("permission_mode"):
        return normalize(str(cfg["permission_mode"]))
    # 兼容 2.6.x：require_approval=false 等价于 full
    return DEFAULT_MODE if cfg.get("require_approval", True) else "full"


def should_block(prompt: str, mode: str) -> tuple[bool, str]:
    """要不要拦下来等人批准。返回 (拦不拦, 原因)。"""
    mode = normalize(mode)
    if mode == "full":
        # push 是唯一的例外：即使 full 也问，因为本地 hook 每次可能不同
        if _PUSH.search(prompt):
            return True, "git push 会触发本地 hook，每次都要你确认"
        return False, ""
    if _PUSH.search(prompt):
        return True, "git push 会触发本地 hook，每次都要你确认"
    if _COMMAND.search(prompt):
        return True, "这条指令包含命令/破坏性操作"
    if mode == "auto_edits" and _EDIT.search(prompt):
        return False, ""       # 自动批准文件编辑
    if mode == "auto":
        # auto 依赖 provider 自己的审查，这里没有；退化成「只拦明显危险的」
        return bool(_COMMAND.search(prompt)), "这条指令看起来有风险"
    return bool(_COMMAND.search(prompt) or _EDIT.search(prompt)), "需要你批准"


def approval_message(prompt: str, reason: str, agent_id: str, mode: str,
                     task_id: str = "") -> dict:
    """构造一条 approval 消息的 meta。UI 据此画「允许 / 拒绝」两个按钮。"""
    return {
        "kind": "approval",
        "reason": reason,
        "agent": agent_id,
        "mode": mode,
        "task": task_id,
        "preview": prompt[:200],
        "once": bool(_PUSH.search(prompt)),  # push 没有「总是允许」
    }


def label(mode: str) -> str:
    return {
        "supervised": " Supervised · 命令和改动都问",
        "auto_edits": "Auto-accept edits · 编辑自动批",
        "auto": "Auto · 只问有风险的",
        "full": "Full access · 全部放行（push 除外）",
    }.get(normalize(mode), mode)
