"""正文图片通道（/api/media）的自测。

守的是「手机能不能看见这张图」这一件事，所以每一项都从 markdown 里真实的写法
出发：绝对路径、file URI、相对路径、data URI、网络图，外加三条必须拒绝的
（不是图片 / 太大 / 不存在）——拒绝的边界比放行更重要，它是一个能读本机文件的
接口。
"""
from __future__ import annotations

import base64
import http.server
import os
import socket
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import media

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


def main() -> None:
    tmp = tempfile.mkdtemp()
    png = os.path.join(tmp, "shot.png")
    with open(png, "wb") as f:
        f.write(PNG)
    txt = os.path.join(tmp, "notes.txt")
    with open(txt, "w", encoding="utf-8") as f:
        f.write("这不是图片")
    big = os.path.join(tmp, "big.png")
    with open(big, "wb") as f:
        f.write(PNG + b"\0" * (media.MAX_BYTES + 10))

    # 相对路径的基准：agent 常写 ![](chart.png)，落点在它的工作目录
    rel_dir = os.path.join(tmp, "proj")
    os.makedirs(rel_dir, exist_ok=True)
    with open(os.path.join(rel_dir, "chart.png"), "wb") as f:
        f.write(GIF)

    data, mime = media.load(png, tmp)
    assert data == PNG and mime == "image/png", mime
    print("[1/7] 绝对路径 OK")

    data, mime = media.load("file://" + png, tmp)
    assert data == PNG and mime == "image/png"
    print("[2/7] file:// OK")

    data, mime = media.load("chart.png", rel_dir)
    assert data == GIF and mime == "image/gif", mime
    print("[3/7] 相对路径（按 agent 工作目录找）OK")

    blob = "data:image/png;base64," + base64.b64encode(PNG).decode()
    data, mime = media.load(blob, tmp)
    assert data == PNG and mime == "image/png"
    print("[4/7] data URI OK")

    # 网络图：起一个最小 http server，验证代取这条路
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                    # noqa: N802
            body = PNG if self.path.startswith("/ok.png") else b"not image"
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):                            # 静音
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        data, mime = media.load(f"http://127.0.0.1:{port}/ok.png", tmp)
        assert data == PNG and mime == "image/png"
        try:
            media.load(f"http://127.0.0.1:{port}/bad.txt", tmp)
        except ValueError as exc:
            assert "不是一张图" in str(exc), exc
        else:
            raise AssertionError("网络图没做图片校验")
        print("[5/7] 网络图代取 OK（非图片被拒）")
    finally:
        srv.shutdown()

    for bad, why in [(txt, "不是图片"), (big, "太大"),
                     ("/nope/none.png", "找不到")]:
        try:
            media.load(bad, tmp)
        except ValueError as exc:
            assert any(k in str(exc) for k in ("图", "大", "找不到")), exc
        else:
            raise AssertionError(f"{why} 没被拒绝：{bad}")
    try:
        media.load("ftp://example.com/a.png", tmp)
    except ValueError as exc:
        assert "不支持" in str(exc), exc
    else:
        raise AssertionError("ftp 没被拒绝")
    print("[6/7] 非图片 / 超限 / 不存在 / 不支持的协议 都被拒绝 OK")

    # 空白与控制字符不该把服务器读崩
    for junk in ("", "   ", "\n\t"):
        try:
            media.load(junk, tmp)
        except ValueError:
            pass
        else:
            raise AssertionError(f"空地址没被拒绝：{junk!r}")
    print("[7/7] 空地址 OK")

    print("media selftest: ALL PASS")


if __name__ == "__main__":
    main()
