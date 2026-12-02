"""鉴权模式自测：确认 token / tailscale 两种模式的行为，以及本机面板不被挡住。

    python auth_mode_selftest.py

用临时 config 和临时数据库，不碰你正在跑的服务。
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
from types import SimpleNamespace

from fastapi import HTTPException


def boot(mode: str, token: str = "") -> tuple[object, SimpleNamespace]:
    d = tempfile.mkdtemp(prefix="agentroom-auth-")
    cfg = {
        "token": token,
        "auth": {
            "mode": mode,
            "allowed_users": ["alice@example.com"],
            "cache_seconds": 10,
        },
    }
    conf = pathlib.Path(d) / "config.json"
    conf.write_text(json.dumps(cfg), encoding="utf-8")
    os.environ["CHATROOM_CONFIG"] = str(conf)
    os.environ["CHATROOM_DB"] = str(pathlib.Path(d) / "db.sqlite")
    os.environ["CHATROOM_STATE"] = str(pathlib.Path(d) / "state.json")

    # server 在 import 时读环境里的配置。第二次 boot 要 reload，
    # 否则拿到的是上一次 import 的模块（同一个进程里 sys.modules 有缓存）。
    import importlib

    if "server" in sys.modules:
        import server
        server = importlib.reload(server)
    else:
        import server

    # 形状要跟 `tailscale status --json` 一致：Peer 是对象、身份靠 UserID 查
    # User 表、地址在 TailscaleIPs 里。写成数组会让解析器静默解析出空表，
    # 而断言却在另一条分支上通过 —— 这个 bug 就是这么被藏了很久的。
    server.TS_AUTH._runner = lambda args: json.dumps({
        "Self": {"UserID": 1},
        "User": {"1": {"LoginName": "alice@example.com"}},
        "Peer": {
            "nodekey:alice-phone": {
                "UserID": 1,
                "TailscaleIPs": ["100.1.2.3"],
            },
        },
    })
    req = SimpleNamespace(
        headers={},
        query_params={},
    )
    return server, req


def verdict(server, req, host: str, token: str = "") -> str:
    server._client_host = lambda _r: host
    if token:
        req.headers = {"x-token": token}
    try:
        server.auth(req)
        return "allow"
    except HTTPException as e:
        return f"deny{e.status_code}"


def main() -> None:
    s, req = boot("tailscale")
    assert s.AUTH_MODE == "tailscale"
    assert verdict(s, req, "100.1.2.3") == "allow", "tailnet 成员应通过"
    assert verdict(s, req, "192.168.1.5") == "deny403", "局域网地址不能通过"
    assert verdict(s, req, "127.0.0.1") == "allow", "本机面板不能挡"
    print("  ok  tailscale 模式")

    s2, req2 = boot("token", token="secret")
    assert s2.AUTH_MODE == "token"
    assert verdict(s2, req2, "100.1.2.3", "secret") == "allow", "老 token 模式仍生效"
    assert verdict(s2, req2, "192.168.1.3", "wrong") == "deny401"
    assert verdict(s2, req2, "192.168.1.3") == "deny401"
    print("  ok  token 模式（向后兼容）")

    print("鉴权模式自测全部通过")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
