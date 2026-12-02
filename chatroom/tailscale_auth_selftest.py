"""tailscale_auth 的自测：不依赖真的 Tailscale，塞假 JSON 进去。

    python tailscale_auth_selftest.py
"""

from __future__ import annotations

import json
import sys

from tailscale_auth import TailscaleAuth

# 必须是 `tailscale status --json` 的真实形状，别图省事写成数组。
# 之前这份假数据写成了 [{"User": ..., "Addresses": ...}]，跟真实输出完全对不上，
# 于是 _refresh 一直解析出空表、tailnet 身份永远认不出来，自测却全绿。
STATUS = json.dumps({
    "Self": {"UserID": 1, "HostName": "server"},
    "User": {
        "1": {"ID": 1, "LoginName": "alice@example.com"},
        "2": {"ID": 2, "LoginName": "bob@example.com"},
    },
    "Peer": {
        "nodekey:aaa": {
            "HostName": "phone",
            "UserID": 1,
            "TailscaleIPs": ["100.1.2.3", "fd7a:115c:a1e0::101"],
        },
        "nodekey:bbb": {
            "HostName": "laptop",
            "UserID": 2,
            "TailscaleIPs": ["100.9.9.9"],
        },
    },
})


class Runner:
    def __init__(self, out: str = STATUS, fail: bool = False) -> None:
        self.out = out
        self.fail = fail
        self.calls = 0

    def __call__(self, args: list[str]) -> str:
        self.calls += 1
        assert args[1:] == ["status", "--json"], args
        if self.fail:
            raise RuntimeError("tailscale: not logged in")
        return self.out


def test_basic() -> None:
    r = Runner()
    a = TailscaleAuth(runner=r)
    assert a.is_trusted("100.1.2.3"), "tailnet IPv4 应该被认出来"
    assert a.identify("fd7a:115c:a1e0::101") == "alice@example.com", "IPv6 也要认"
    assert a.identify("100.9.9.9") == "bob@example.com"
    assert not a.is_trusted("192.168.1.5"), "局域网地址不能当 tailnet 身份"
    assert not a.is_trusted(""), "空地址不能认"
    assert r.calls == 1, f"10 秒内应该只查一次，实际 {r.calls} 次"
    assert a.self_login() == "alice@example.com", "本机登录名要能从 Self.UserID 查出来"


def test_allowed_users() -> None:
    a = TailscaleAuth(runner=Runner(), allowed_users=["ALICE@example.com"])
    assert a.is_trusted("100.1.2.3")
    assert not a.is_trusted("100.9.9.9"), "名单外的 tailnet 用户必须拒绝"


def test_fail_closed() -> None:
    a = TailscaleAuth(runner=Runner(fail=True))
    assert not a.is_trusted("100.1.2.3"), "Tailscale 挂了必须 fail closed"
    assert "not logged in" in a.last_error

    b = TailscaleAuth(runner=Runner(out="not json"))
    assert not b.is_trusted("100.1.2.3"), "坏 JSON 也必须拒绝"


def test_cache_and_reconfigure() -> None:
    r = Runner()
    a = TailscaleAuth(runner=r, cache_seconds=10)
    a.is_trusted("100.1.2.3")
    a.is_trusted("100.1.2.3")
    assert r.calls == 1

    # 改配置要立刻生效，不能等缓存过期
    a.configure("tailscale", ["bob@example.com"], 10)
    assert not a.is_trusted("100.1.2.3")
    assert a.is_trusted("100.9.9.9")
    assert r.calls == 2


def test_binary_fallback() -> None:
    """打包成 App 后 PATH 里没有 /usr/local/bin，命令名必须还能解析出来。

    真实故障：Finder 启动的进程 PATH 只有 /usr/bin:/bin:/usr/sbin:/sbin，
    `tailscale` 在 /usr/local/bin 下，于是永远找不到 —— 面板显示「未登录」、
    tailnet 身份恒为空，手机端只能 401。这里把候选路径指向一个临时文件，
    确认按绝对路径兜底这条路是通的。
    """
    import os
    import tailscale_auth as mod

    tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".selftest-tailscale")
    with open(tmp, "w") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(tmp, 0o755)
    old = mod._BIN_CANDIDATES
    try:
        mod._BIN_CANDIDATES = (tmp,)
        a = TailscaleAuth(cmd="tailscale-does-not-exist")
        assert a._binary() == tmp, f"应该兜底到候选路径，实际 {a._binary()}"
        # 绝对路径原样返回，不再去找
        b = TailscaleAuth(cmd=tmp)
        assert b._binary() == tmp
    finally:
        mod._BIN_CANDIDATES = old
        os.unlink(tmp)


def main() -> None:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ok  {name}")
    print("tailscale_auth 自测全部通过")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
