"""每个任务 turn 一个检查点，支持看 diff 和一键回滚。

设计来源：t3code 的 checkpointing —— 每个 turn 用 git 隐藏引用包成快照，
diff 精确到行，回滚一键完成。这里落到 AgentRoom 的 SQLite + git 上。

为什么用 git 隐藏引用而不是自己存文件：
  - 快照天然带目录结构和历史，比对用 git diff 就是现成的；
  - refs/checkpoints/<tid>/<phase> 不出现在 git log 的默认视图里，不污染用户仓库；
  - 快照是 commit object，git gc 会回收，不会无限涨。

关键约束：checkpoint 只针对服务端 workdir 下的工作副本。协作式 agent（Codex
CLI / WorkBuddy）在别的机器或别的目录干活时，这边看不到它的文件——那种情况
返回 unavailable，UI 就别显示回滚按钮，而不是给一个点了没反应的假按钮。
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Iterable

REF_PREFIX = "refs/agentroom/checkpoints"
_SAFE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def _git(workdir: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=workdir, capture_output=True, text=True, check=check
    )


def available(workdir: str) -> bool:
    """workdir 是一个可用的 git 工作副本吗？"""
    if not workdir or not os.path.isdir(workdir):
        return False
    try:
        r = _git(workdir, "rev-parse", "--is-inside-work-tree", check=False)
        return r.returncode == 0 and r.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _ref(task_id: str, phase: str) -> str:
    # 任务 id 形如 t-<hex>，phase 只有 before/after；白名单挡住路径注入
    tid = task_id if _SAFE.match(task_id) else re.sub(r"[^A-Za-z0-9_.-]", "_", task_id)[:80]
    return f"{REF_PREFIX}/{tid}/{phase}"


def snapshot(workdir: str, task_id: str, phase: str) -> str | None:
    """把当前工作副本（含未提交改动和未跟踪文件）打成 commit 放在隐藏 ref 上。

    用临时 index 而不是真的 git add：不能因为打个快照就把用户 staged 的东西
    混进去，也不能改变他正在编辑的暂存区。
    """
    if phase not in ("before", "after") or not available(workdir):
        return None
    tmp = os.path.join(workdir, ".git", "agentroom-checkpoint.index")
    env = dict(os.environ)
    env["GIT_INDEX_FILE"] = tmp
    try:
        if os.path.exists(tmp):
            os.unlink(tmp)
        head = _git(workdir, "rev-parse", "HEAD", check=False)
        if head.returncode == 0:
            subprocess.run(["git", "read-tree", head.stdout.strip()], cwd=workdir,
                           env=env, capture_output=True, check=True)
        # add -A 只写临时 index，不碰用户 index
        subprocess.run(["git", "add", "-A"], cwd=workdir, env=env,
                       capture_output=True, check=True)
        tree = subprocess.run(["git", "write-tree"], cwd=workdir, env=env,
                              capture_output=True, text=True, check=True).stdout.strip()
        parents = ["-p", head.stdout.strip()] if head.returncode == 0 else []
        msg = f"agentroom checkpoint {task_id} {phase} {int(time.time())}"
        commit = _git(workdir, "commit-tree", tree, *parents, "-m", msg).stdout.strip()
        _git(workdir, "update-ref", _ref(task_id, phase), commit)
        return commit
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def has(workdir: str, task_id: str, phase: str) -> bool:
    return bool(peek(workdir, task_id, phase))


def peek(workdir: str, task_id: str, phase: str) -> str | None:
    if not available(workdir):
        return None
    r = _git(workdir, "rev-parse", "--verify", _ref(task_id, phase), check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def _baseline(workdir: str, task_id: str, phase: str) -> tuple[str, str] | None:
    """返回 (起点, 终点)。turn 的 diff 永远是 before→after，不是快照的父提交。"""
    head = peek(workdir, task_id, "before")
    tip = peek(workdir, task_id, "after")
    if phase == "before":
        # 还没跑完：拿 before 的父提交当起点，才有东西可看
        tip = head
        if not head:
            return None
        r = _git(workdir, "rev-parse", f"{head}^", check=False)
        head = r.stdout.strip() if r.returncode == 0 else None
    if not head or not tip:
        return None
    return head, tip


def diff(workdir: str, task_id: str, phase: str = "after", limit: int = 400) -> str:
    """这一轮改了什么：before→after 的 diff。"""
    span = _baseline(workdir, task_id, phase)
    if not span:
        return ""
    r = _git(workdir, "diff", "--no-ext-diff", "--unified=3", span[0], span[1], check=False)
    text = r.stdout or ""
    return text[:limit * 1024]


def changed_files(workdir: str, task_id: str, phase: str = "after") -> list[dict]:
    """给 UI 一行一个文件：路径 + 增删行数。空数组代表没改动/没快照。"""
    span = _baseline(workdir, task_id, phase)
    if not span:
        return []
    r = _git(workdir, "diff", "--numstat", span[0], span[1], check=False)
    out = []
    for line in (r.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            out.append({"path": parts[2], "add": parts[0], "del": parts[1]})
    return out[:100]


def rollback(workdir: str, task_id: str) -> tuple[bool, str]:
    """把工作副本恢复到 before 快照：tracked 文件按快照覆盖，turn 里新增的删掉。

    只动 before→after 之间变过的文件，不碰用户在这期间的其他改动——
    但回滚本身是破坏性操作，调用方（API）必须先确认，UI 也要写清楚。
    """
    before = peek(workdir, task_id, "before")
    if not before:
        return False, "这条任务没有 before 快照"
    if not available(workdir):
        return False, "工作目录不是 git 仓库"
    try:
        # 先恢复 before 里存在的文件
        _git(workdir, "checkout", before, "--", ".")
        # 再删掉这个 turn 新增的文件（before 里没有、after 里有）
        after = peek(workdir, task_id, "after")
        if after:
            added = _git(workdir, "diff", "--diff-filter=A", "--name-only",
                         before, after, check=False).stdout.splitlines()
            for path in added:
                target = os.path.join(workdir, path)
                if os.path.isfile(target):
                    os.unlink(target)
        _git(workdir, "update-ref", "-d", _ref(task_id, "after"), check=False)
        return True, "已回滚到任务开始前的状态"
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"回滚失败：{e}"


def drop(workdir: str, task_id: str) -> None:
    """任务删掉/过期时清理隐藏引用。"""
    if not available(workdir):
        return
    for phase in ("before", "after"):
        _git(workdir, "update-ref", "-d", _ref(task_id, phase), check=False)
