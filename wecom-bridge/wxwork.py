"""企业微信回调加解密 + 群机器人推送。仅依赖 pycryptodome。"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
import urllib.request

from Crypto.Cipher import AES


class WXBizMsgCrypt:
    """企业微信回调消息的签名校验与 AES 解密（PKCS7 + 32 字节随机前缀）。"""

    def __init__(self, token: str, encoding_aes_key: str, receive_id: str):
        self.token = token
        self.receive_id = receive_id
        self.key = base64.b64decode(encoding_aes_key + "=")

    def verify_url(self, signature: str, timestamp: str, nonce: str, echostr: str) -> str:
        """GET 校验回调地址时用，返回明文 echostr。"""
        self._check(signature, timestamp, nonce, echostr)
        return self._decrypt(echostr)

    def decrypt(self, signature: str, timestamp: str, nonce: str, encrypted: str) -> str:
        """POST 收到消息时用，返回解密后的 XML 字符串。"""
        self._check(signature, timestamp, nonce, encrypted)
        return self._decrypt(encrypted)

    def _check(self, signature: str, timestamp: str, nonce: str, encrypted: str) -> None:
        raw = "".join(sorted([self.token, timestamp, nonce, encrypted]))
        if hashlib.sha1(raw.encode("utf-8")).hexdigest() != signature:
            raise ValueError("签名校验失败")

    def _decrypt(self, b64: str) -> str:
        cipher = AES.new(self.key, AES.MODE_CBC, self.key[:16])
        plain = cipher.decrypt(base64.b64decode(b64))
        pad = plain[-1]
        if pad < 1 or pad > 32:
            raise ValueError("padding 异常")
        plain = plain[:-pad]
        msg_len = struct.unpack(">I", plain[16:20])[0]
        msg = plain[20:20 + msg_len].decode("utf-8")
        receive_id = plain[20 + msg_len:].decode("utf-8")
        if self.receive_id and receive_id != self.receive_id:
            raise ValueError("receive_id 不匹配")
        return msg


def send_to_group(webhook_url: str, text: str, max_len: int = 1600) -> list:
    """群机器人推送。企业微信单条 text 上限约 2048 字节，这里按字符保守分片。"""
    results = []
    text = text or "(空)"
    for i in range(0, len(text), max_len):
        payload = json.dumps(
            {"msgtype": "text", "text": {"content": text[i:i + max_len]}},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            webhook_url, data=payload, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            results.append(json.loads(resp.read().decode("utf-8")))
    return results
