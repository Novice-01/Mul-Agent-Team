"""离线自测：模拟企业微信的加密，验证验签、解密、分派、回推整条链路。

不需要企业微信账号，不联网。运行：
    python selftest.py
"""

import base64
import hashlib
import json
import os
import struct
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from Crypto.Cipher import AES

TOKEN = "testtoken2026"
AES_KEY = base64.b64encode(os.urandom(32)).decode().rstrip("=")
CORP = "wwtest0000000000"


def encrypt(msg: str, receive_id: str) -> str:
    body = msg.encode("utf-8")
    plain = os.urandom(16) + struct.pack(">I", len(body)) + body + receive_id.encode("utf-8")
    pad = 32 - len(plain) % 32
    plain += bytes([pad]) * pad
    key = base64.b64decode(AES_KEY + "=")
    return base64.b64encode(AES.new(key, AES.MODE_CBC, key[:16]).encrypt(plain)).decode()


def sign(ts: str, nonce: str, enc: str) -> str:
    return hashlib.sha1("".join(sorted([TOKEN, ts, nonce, enc])).encode()).hexdigest()


def main() -> None:
    tmp = tempfile.mkdtemp()
    cfg = {
        "corp_id": CORP,
        "agent_id": "1000002",
        "token": TOKEN,
        "encoding_aes_key": AES_KEY,
        "webhook_url": "http://127.0.0.1:1/never",
        "allow_users": ["zhangsan"],
        "default_agent": "codex",
        "workdir": tmp,
        "inbox_dir": os.path.join(tmp, "inbox"),
        "outbox_dir": os.path.join(tmp, "outbox"),
        "port": 0,
        "codex_cmd": ["codex", "exec", "{prompt}"],
        "timeout": 5,
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)

    os.environ["WECOM_BRIDGE_CONFIG"] = cfg_path
    import app

    pushed = []
    app.wxwork.send_to_group = lambda url, text, max_len=1600: pushed.append(text) or [{"errcode": 0}]

    srv = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/wecom/callback"

    ts, nonce = str(int(time.time())), "1234567890"

    echo_enc = encrypt("hello-echo", CORP)
    qs = urllib.parse.urlencode({"msg_signature": sign(ts, nonce, echo_enc), "timestamp": ts, "nonce": nonce, "echostr": echo_enc})
    url = f"{base}?{qs}"
    got = urllib.request.urlopen(url, timeout=5).read().decode()
    assert got == "hello-echo", f"GET 校验失败: {got!r}"
    print("[1/3] 回调地址校验通过")

    inner = (
        f"<xml><ToUserName><![CDATA[{CORP}]]></ToUserName>"
        "<FromUserName><![CDATA[zhangsan]]></FromUserName>"
        f"<CreateTime>{int(time.time())}</CreateTime>"
        "<MsgType><![CDATA[text]]></MsgType>"
        "<Content><![CDATA[/s]]></Content>"
        "<MsgId>1000001</MsgId>"
        "<AgentID>1000002</AgentID></xml>"
    )
    enc = encrypt(inner, CORP)
    outer = f"<xml><ToUserName><![CDATA[{CORP}]]></ToUserName><Encrypt><![CDATA[{enc}]]></Encrypt><AgentID>1000002</AgentID></xml>"
    post_qs = urllib.parse.urlencode({"msg_signature": sign(ts, nonce, enc), "timestamp": ts, "nonce": nonce})
    post_url = f"{base}?{post_qs}"
    req = urllib.request.Request(post_url, data=outer.encode(), headers={"Content-Type": "text/xml"})
    ack = urllib.request.urlopen(req, timeout=5).read().decode()
    assert ack == "success", f"POST 应答异常: {ack!r}"
    print("[2/3] 消息解密成功，已即时应答 success")

    for _ in range(50):
        if pushed:
            break
        time.sleep(0.1)
    assert pushed, "没有收到回推消息"
    assert "最近结果" in pushed[0], f"回推内容异常: {pushed[0]!r}"
    print("[3/3] 分派与回推正常：", pushed[0].splitlines()[0])

    srv.shutdown()
    print("\n全部通过。把 config.example.json 填好即可上真机。")


if __name__ == "__main__":
    main()
