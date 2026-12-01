"""服务端配对流程端到端自测（假 tailnet 身份，不依赖真 Tailscale）。

    python pair_flow_selftest.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

d = tempfile.mkdtemp(prefix="agentroom-pairflow-")
conf = pathlib.Path(d) / "config.json"
conf.write_text(json.dumps({
    "token": "",
    "auth": {"mode": "tailscale", "allowed_users": ["alice@example.com"]},
}), encoding="utf-8")
os.environ["CHATROOM_CONFIG"] = str(conf)
os.environ["CHATROOM_DB"] = str(pathlib.Path(d) / "db.sqlite")
os.environ["CHATROOM_STATE"] = str(pathlib.Path(d) / "state.json")

import db
import server

db.init()
server.TS_AUTH._runner = lambda args: json.dumps({
    "Peer": [{"User": "alice@example.com", "Addresses": ["100.1.2.3"]}]
})
server._client_host = lambda req: "100.1.2.3"
client = TestClient(server.app)


def main() -> None:
    code, _ = db.create_pair_code()

    # 没有设备时，tailnet 身份本身就能访问
    r = client.get("/api/state")
    assert r.status_code == 200, (r.status_code, r.text[:200])
    print("  ok  首次访问（尚无设备）放行")

    # 换码；错码不能换
    r = client.post("/api/pair", json={"code": "WRONGCOD"})
    assert r.status_code == 400, r.text
    r = client.post("/api/pair", json={"code": code})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert len(token) >= 32
    print("  ok  一次性码换设备令牌")

    # 码不能复用
    r = client.post("/api/pair", json={"code": code})
    assert r.status_code == 400
    print("  ok  配对码不可复用")

    # 配对后必须带设备令牌
    r = client.get("/api/state")
    assert r.status_code == 403, r.text
    r = client.get("/api/state", headers={"x-device-token": "wrong"})
    assert r.status_code == 403, r.text
    r = client.get("/api/state", headers={"x-device-token": token})
    assert r.status_code == 200, r.text[:200]
    print("  ok  设备令牌生效，错的令牌被拒")

    # WS 同规则：没令牌 / 错令牌都应握手期被拒（关闭码 4403）
    for hdr in ({}, {"x-device-token": "wrong"}):
        try:
            with client.websocket_connect("/ws", headers=hdr):
                raise AssertionError(f"WS 应当被拒绝（{hdr}）")
        except WebSocketDisconnect as exc:
            assert exc.code == 4403, (hdr, exc.code)
    # 正确令牌能收到 bootstrap
    with client.websocket_connect("/ws", headers={"x-device-token": token}) as ws:
        assert ws.receive_text()
    print("  ok  WS 也走设备令牌校验")

    # 撤销立刻生效
    devices = db.list_devices()
    assert len(devices) == 1
    db.revoke_device(devices[0]["id"])
    r = client.get("/api/state", headers={"x-device-token": token})
    assert r.status_code == 403, r.text
    print("  ok  撤销后令牌立即失效")

    # 别的 tailnet 用户进不来
    server._client_host = lambda req: "100.9.9.9"
    r = client.get("/api/state", headers={"x-device-token": token})
    assert r.status_code == 403, r.text
    print("  ok  非白名单邮箱被拒")

    print("配对流程端到端自测全部通过")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
