"""验证「房间上下文」由服务端决定，且默认一个字的噪音都不加。

用户的原话是「我发一句话，会话里怎么还带上了聊天室的信息」——那段前缀是
`server._context_for()` 拼的，以前无条件添加。现在三档：off（默认）/ brief / full，
派活时由服务端决定；客户端只管把话原样转过来。

跑法：python3 room_context_selftest.py
每个档位用一个独立的子进程 import server（配置是 import 时读的），
这样不用起 HTTP 服务也能把「最终交给成员的文本」测到。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

CHATROOM = os.path.dirname(os.path.abspath(__file__))
RAW = "C吧 还要修复一个app的问题"

PROBE = r'''
import json, sys
import server, sessions

task = {"prompt": %(raw)r}
plain = object()                                   # 不是 CDPSession 的普通会话
cdp = sessions.CDPSession.__new__(sessions.CDPSession) if hasattr(sessions, "CDPSession") else None

out = {
    "ctx": server._context_for("codex"),
    "plain": server._prompt_for(task, "codex", plain),
}
if cdp is not None:
    out["cdp"] = server._prompt_for(task, "codex", cdp)
print(json.dumps(out, ensure_ascii=False))
'''


def probe(cfg_extra: dict) -> dict:
    tmp = tempfile.mkdtemp()
    try:
        cfg = {
            "token": "room-context-selftest",
            "port": 8099,
            "workdir": tmp,
            "codex_cmd": ["codex-not-installed", "exec", "{prompt}"],
            "session_mode": {"codex": "duplex", "workbuddy": "cooperative",
                             "antigravity": "cooperative"},
            "sessions": {},
            "scheduler": {"enabled": False},
        }
        cfg.update(cfg_extra)
        cfg_path = os.path.join(tmp, "config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

        env = dict(os.environ)
        env["CHATROOM_CONFIG"] = cfg_path
        env["CHATROOM_DB"] = os.path.join(tmp, "room.db")
        env["CODEX_HOME"] = os.path.join(tmp, "codex_home")
        code = PROBE % {"raw": RAW}
        r = subprocess.run([sys.executable, "-c", code], cwd=CHATROOM, env=env,
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise SystemExit("子进程失败：\n" + (r.stderr or "")[-800:])
        line = [l for l in r.stdout.splitlines() if l.startswith("{")][-1]
        return json.loads(line)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    # 1. 默认（配置里没有这一项）：原话直发
    d = probe({})
    assert d["ctx"] == "", d
    assert d["plain"] == RAW, d["plain"]
    print("[1/4] 默认 off：交给成员的就是原话，一个字都不加")

    # 2. brief：只塞一行成员状态，不带内部事件名
    d = probe({"room_context": "brief"})
    assert "其他成员" in d["ctx"], d
    assert "最近动作" not in d["ctx"], d
    assert d["plain"].startswith("[房间上下文]") and "[我的任务]" in d["plain"], d["plain"]
    print("[2/4] brief：只有一行「其他成员」，没有最近动作")
    print("     " + d["plain"].splitlines()[0])

    # 3. full：连最近动作一起塞（多成员并行时才用）
    d = probe({"room_context": "full"})
    assert "最近动作" in d["ctx"], d
    print("[3/4] full：成员状态 + 最近动作，仍然是可选项")

    # 4. CDP 直控的会话：它自己有上下文，config 填什么都不塞
    d = probe({"room_context": "full"})
    if "cdp" in d:
        assert d["cdp"] == RAW, d["cdp"]
        print("[4/4] CDP 会话不受配置影响，始终原话")
    else:
        print("[4/4] 跳过：本版本没有 CDPSession")

    print("\n房间上下文验证通过。")


if __name__ == "__main__":
    main()
