"""设备配对链路自测（不依赖 Tailscale）。

    python pair_selftest.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

d = tempfile.mkdtemp(prefix="agentroom-pair-")
os.environ["CHATROOM_DB"] = str(pathlib.Path(d) / "db.sqlite")

import db

db.init()


def main() -> None:
    code, expires = db.create_pair_code()
    assert len(code) == 8 and expires > 0
    assert db.consume_pair_code(code), "新码应当可用"
    assert not db.consume_pair_code(code), "一次性码不能复用"
    assert not db.consume_pair_code("BADCODE!"), "错码必须拒绝"
    print("  ok  配对码单次有效")

    assert not db.pairing_required(), "从没配对过时不应该强制配对"
    tok = "test-device-token-123"
    did = db.add_device("me@example.com", "测试手机", tok)
    assert db.pairing_required()
    assert db.verify_device_token(tok) == "me@example.com"
    assert db.verify_device_token("wrong") is None
    print("  ok  设备令牌签发与校验")

    db.revoke_device(did)
    assert db.verify_device_token(tok) is None, "撤销的令牌必须立即失效"
    # 撤销最后一台也必须继续强制配对：否则「全撤销」等于把门打开
    assert db.pairing_required(), "撤销全部设备不得解除强制配对"
    print("  ok  撤销立即生效，且不解除强制配对")

    db.add_device("me@example.com", "第二台", "tok2")
    db.reset_pairing()
    assert not db.pairing_required(), "重置后回到初始状态"
    assert db.verify_device_token("tok2") is None, "重置必须清掉旧令牌"
    print("  ok  显式重置才解除强制配对")

    print("设备配对自测全部通过")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
