"""验证投递式通道（queue）：投递 → 盯 rollout → 流式取回 → 收工。

不碰真 codex、不花额度：造一个假的可执行文件冒充 `codex`，它只做三件事——
报 daemon 活着、收下 queue、再派一个「后台写手」按时间顺序往 rollout 里追加事件。
真实时序是 `codex queue` 立刻返回、跑那一轮的是 daemon，所以流式那一段必须
用后台写手复现，否则永远只测到「一次性写完」这种情况。

运行：python3 codex_queue_selftest.py
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TID = "01a241e2-98d7-7170-bbaa-9152045e0e11"

WRITER = """
import json, sys, time
path = sys.argv[1]
def line(**kw):
    return json.dumps(kw, ensure_ascii=False) + "\\n"
def ev(**p):
    return line(type="event_msg", payload=p)
def say(t):
    return line(type="response_item", payload={
        "type": "message", "role": "assistant",
        "content": [{"type": "input_text", "text": t}]})
with open(path, "a", encoding="utf-8") as f:
    f.write(ev(type="task_started", turn_id="t1")); f.flush()
    f.write(say("\u7b2c\u4e00\u6bb5")); f.flush()
    time.sleep(0.9)
    f.write(say("\u7b2c\u4e8c\u6bb5")); f.flush()
    time.sleep(0.5)
    f.write(ev(type="task_complete", turn_id="t1",
               last_agent_message="\u7b2c\u4e00\u6bb5\\n\\n\u7b2c\u4e8c\u6bb5 \u2014\u2014 \u6700\u7ec8\u7248"))
"""

FAKE = """#!/usr/bin/env python3
import os, subprocess, sys

ROOT = os.environ["FAKE_ROLLOUT"]
MODE = os.environ.get("FAKE_MODE", "ok")
WRITER = {writer!r}
args = sys.argv[1:]

if args[:3] == ["app-server", "daemon", "version"]:
    if MODE == "no-daemon":
        print("Error: failed to connect to app-server-control.sock", file=sys.stderr)
        sys.exit(1)
    print('{{"cli":"fake","app":"fake"}}')
    sys.exit(0)

if args[:3] == ["app-server", "daemon", "start"]:
    print("started")
    sys.exit(0)

if args and args[0] == "queue":
    th = args[args.index("--thread") + 1]
    msg = args[args.index("--message") + 1]
    assert th and msg
    if MODE == "ok":
        subprocess.Popen([sys.executable, "-c", WRITER, ROOT],
                         start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # silent：什么都不写，模拟「排进队列了但没人接手」
    print("Queued message for thread " + th + ".")
    sys.exit(0)

print("unknown args", args, file=sys.stderr)
sys.exit(2)
""".format(writer=WRITER)


def build(tmp: str, mode: str = "ok") -> dict:
    """造出假 codex + 配置 + 一条已存在的会话文件。"""
    sessions_dir = os.path.join(tmp, "codex_home", "sessions", "2026", "12", "05")
    os.makedirs(sessions_dir)
    path = os.path.join(sessions_dir, f"rollout-2026-12-05T00-28-19-{TID}.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "session_meta", "payload": {"session_id": TID}},
                           ensure_ascii=False) + "\n")
        f.write(json.dumps({"type": "event_msg",
                            "payload": {"type": "task_complete",
                                        "last_agent_message": "上一轮的旧答复"}},
                           ensure_ascii=False) + "\n")

    exe = os.path.join(tmp, "codex")
    with open(exe, "w", encoding="utf-8") as f:
        f.write(FAKE)
    os.chmod(exe, 0o755)

    os.environ["CODEX_HOME"] = os.path.join(tmp, "codex_home")
    os.environ["FAKE_ROLLOUT"] = path
    os.environ["FAKE_MODE"] = mode

    return {
        "workdir": tmp,
        "codex_cmd": [exe, "exec", "{prompt}"],
        "sessions": {"codex": {"id": TID}},
        "timeout": 30,
        "codex_queue_pick_timeout": 3,
        "codex_queue_poll": 0.15,
    }


async def case_ok(tmp: str) -> None:
    import sessions

    sess = sessions.CodexQueueSession("codex", build(tmp))
    chunks: list[str] = []

    async def on_chunk(text: str) -> None:
        chunks.append(text)

    text, ok = await sess.run("手机发来的问题", on_chunk)
    assert ok, text
    assert text == "第一段\n\n第二段 —— 最终版", repr(text)
    assert "上一轮的旧答复" not in text, "旧内容被算进这一轮了"
    assert "".join(chunks) == text, chunks
    assert len(chunks) >= 2, f"应该分几次推给前端，实际 {chunks}"
    print("[1/3] 投递 → 追 rollout → 流式取回 → 用最终答复收工")
    print("     chunks =", chunks)


async def case_no_daemon(tmp: str) -> None:
    import sessions

    sess = sessions.CodexQueueSession("codex", build(tmp, "no-daemon"))
    text, ok = await sess.run("喂", None)
    assert not ok, text
    assert "app-server" in text and "切回" in text, text
    print("[2/3] daemon 起不来 → 直接说清楚，不硬投")


async def case_no_pick(tmp: str) -> None:
    import sessions

    cfg = build(tmp, "silent")
    cfg["codex_queue_pick_timeout"] = 1.0
    sess = sessions.CodexQueueSession("codex", cfg)
    text, ok = await sess.run("喂", None)
    assert not ok, text
    assert "没人接单" in text, text
    print("[3/3] 排队了但没人接 → 超时后明确报「没人接单」")


def main() -> None:
    tmp = tempfile.mkdtemp()
    try:
        asyncio.run(case_ok(tmp))
        for name, fn in (("b", case_no_daemon), ("c", case_no_pick)):
            sub = os.path.join(tmp, name)
            os.makedirs(sub)
            asyncio.run(fn(sub))
        print("\n投递式通道验证通过。")
    finally:
        for k in ("CODEX_HOME", "FAKE_ROLLOUT", "FAKE_MODE"):
            os.environ.pop(k, None)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
