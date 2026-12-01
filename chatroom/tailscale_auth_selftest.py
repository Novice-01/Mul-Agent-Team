"""tailscale_auth 的自测：不依赖真的 Tailscale，塞假 JSON 进去。

    python tailscale_auth_selftest.py
"""

from __future__ import annotations

import json
import sys

from tailscale_auth import TailscaleAuth

STATUS = json.dumps({
    "Peer": [
        {
            "User": "alice@example.com",
            "Addresses": ["100.1.2.3", "fd7a:115c:a1e0::101"],
        },
        {
            "User": "bob@example.com",
            "Addresses": ["100.9.9.9"],
        },
    ]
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
