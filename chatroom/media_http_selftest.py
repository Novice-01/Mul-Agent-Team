"""端到端：真的起一个服务端（临时库、临时配置），从 HTTP 上取一张图。

media_selftest 测的是「读得对不对」，这一条测的是「端点接得对不对」：鉴权有没有
绕过去、404 文案能不能看懂、响应头是不是图片。手机端只认 HTTP，读文件那半段
通了不代表这一半也通。
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.environ["CHATROOM_DB"] = os.path.join(TMP, "test.db")
os.environ["CHATROOM_CONFIG"] = os.path.join(TMP, "config.json")
os.environ["CHATROOM_ARTIFACTS"] = os.path.join(TMP, "artifacts")
with open(os.environ["CHATROOM_CONFIG"], "w", encoding="utf-8") as f:
    json.dump({"token": "media-test", "port": 0, "workdir": TMP}, f)

sys.path.insert(0, HERE)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def main() -> None:
    from fastapi.testclient import TestClient
    import server

    png = os.path.join(TMP, "shot.png")
    with open(png, "wb") as f:
        f.write(PNG)

    with TestClient(server.app) as c:
        r = c.get("/api/media", params={"src": png})
        assert r.status_code in (401, 403), r.status_code
        print("[1/4] 没有 token 被挡（401）OK")

        r = c.get("/api/media", params={"src": png, "token": "media-test"})
        assert r.status_code == 200, (r.status_code, r.text)
        assert r.headers["content-type"].startswith("image/png"), r.headers
        assert r.content == PNG, len(r.content)
        assert r.headers.get("x-content-type-options") == "nosniff"
        print("[2/4] 本地绝对路径 → 真图片 OK")

        blob = "data:image/png;base64," + base64.b64encode(PNG).decode()
        r = c.get("/api/media", params={"src": blob, "token": "media-test"})
        assert r.status_code == 200 and r.content == PNG
        print("[3/4] data URI OK")

        r = c.get("/api/media", params={"src": "/nope/x.png", "token": "media-test"})
        assert r.status_code == 404, r.status_code
        assert "找不到" in r.json()["detail"], r.text
        print("[4/4] 不存在 → 404 且说得清 OK（" + r.json()["detail"] + "）")

    print("media http selftest: ALL PASS")


if __name__ == "__main__":
    main()
