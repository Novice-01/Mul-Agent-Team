"""企业微信 → 本机 agent 的调度器。

收：企业微信自建应用的回调（加密 XML），收到指令后立刻返回 success（5 秒限制），
    真正的工作丢到后台线程。
发：企业微信群机器人 webhook（不需要企业可信 IP，家宽动态 IP 也不受影响）。
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import traceback
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import agents
import wxwork

BASE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.environ.get("WECOM_BRIDGE_CONFIG") or os.path.join(BASE, "config.json")
with open(CFG_PATH, encoding="utf-8") as f:
    CFG = json.load(f)

CRYPT = wxwork.WXBizMsgCrypt(CFG["token"], CFG["encoding_aes_key"], CFG["corp_id"])
SEEN: dict = {}
SEEN_LOCK = threading.Lock()
LOG_LOCK = threading.Lock()

HELP = """指令格式
直接说话 → 交给默认 agent（{default}）
/c 内容 → Codex 执行
/w 内容 → 投递给 WorkBuddy（1 分钟内领取）
/s      → 看最近结果
/h      → 这条帮助"""


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    with LOG_LOCK:
        with open(os.path.join(BASE, "bridge.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    print(line, flush=True)


def reply(text: str) -> None:
    try:
        wxwork.send_to_group(CFG["webhook_url"], text)
    except Exception as exc:
        log(f"推送失败: {exc}")


def seen_before(msg_id: str) -> bool:
    """企业微信 5 秒内没收到响应会重试，用 MsgId 去重。"""
    now = time.time()
    with SEEN_LOCK:
        for k, ts in list(SEEN.items()):
            if now - ts > 300:
                SEEN.pop(k, None)
        if msg_id and msg_id in SEEN:
            return True
        if msg_id:
            SEEN[msg_id] = now
    return False


def handle_command(text: str) -> None:
    text = (text or "").strip()
    if not text:
        return

    if text in ("/h", "/help", "帮助"):
        reply(HELP.format(default=CFG.get("default_agent", "codex")))
        return

    if text in ("/s", "/status", "状态"):
        reply("最近结果：\n" + agents.read_outbox(CFG))
        return

    if text.startswith(("/c ", "/codex ")):
        prompt = text.split(" ", 1)[1].strip()
        reply(f"Codex 开始执行：{prompt[:80]}")
        out = agents.run_codex(prompt, CFG)
        reply(f"Codex 完成\n\n{out}")
        return

    if text.startswith(("/w ", "/wb ")):
        prompt = text.split(" ", 1)[1].strip()
        tid = agents.send_to_workbuddy(prompt, CFG)
        reply(f"已投递给 WorkBuddy，任务号 {tid}，约 1 分钟内领取。")
        return

    if CFG.get("default_agent", "codex") == "workbuddy":
        tid = agents.send_to_workbuddy(text, CFG)
        reply(f"已投递给 WorkBuddy，任务号 {tid}。")
    else:
        reply(f"Codex 开始执行：{text[:80]}")
        out = agents.run_codex(text, CFG)
        reply(f"Codex 完成\n\n{out}")


def watch_outbox() -> None:
    """WorkBuddy 把结果写进 outbox，这里负责推回手机。"""
    outbox = CFG["outbox_dir"]
    done = os.path.join(outbox, "done")
    os.makedirs(done, exist_ok=True)
    while True:
        try:
            for name in sorted(os.listdir(outbox)):
                path = os.path.join(outbox, name)
                if not name.endswith(".json") or not os.path.isfile(path):
                    continue
                try:
                    with open(path, encoding="utf-8") as f:
                        d = json.load(f)
                    reply(f"WorkBuddy 完成（{d.get('id', name)}）\n\n{d.get('result', '(空)')}")
                except Exception as exc:
                    log(f"outbox 解析失败 {name}: {exc}")
                shutil.move(path, os.path.join(done, name))
        except Exception as exc:
            log(f"outbox 扫描异常: {exc}")
        time.sleep(8)


class Handler(BaseHTTPRequestHandler):
    server_version = "WecomBridge/1.0"

    def log_message(self, *args):
        pass

    def _send(self, body: bytes = b"success", code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            return self._send(b"ok")
        if parsed.path != "/wecom/callback":
            return self._send(b"ok")
        q = parse_qs(parsed.query)
        try:
            echo = CRYPT.verify_url(
                q["msg_signature"][0], q["timestamp"][0], q["nonce"][0], q["echostr"][0]
            )
            log("回调地址校验通过")
            self._send(echo.encode("utf-8"))
        except Exception as exc:
            log(f"回调校验失败: {exc}")
            self._send(b"fail", 403)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/wecom/callback":
            return self._send(b"ok")
        q = parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            outer = ET.fromstring(body)
            encrypted = outer.findtext("Encrypt") or ""
            plain = CRYPT.decrypt(
                q["msg_signature"][0], q["timestamp"][0], q["nonce"][0], encrypted
            )
        except Exception as exc:
            log(f"解密失败: {exc}")
            return self._send(b"success")

        # 先回 success，避免企业微信 5 秒超时重试
        self._send(b"success")

        try:
            msg = ET.fromstring(plain)
            user = msg.findtext("FromUserName") or ""
            content = msg.findtext("Content") or ""
            msg_id = msg.findtext("MsgId") or ""
        except Exception:
            log("内层 XML 解析失败")
            return

        allow = CFG.get("allow_users") or []
        if allow and user not in allow:
            log(f"拒绝非白名单用户: {user}")
            return
        if seen_before(msg_id):
            return

        log(f"收到 {user}: {content[:60]}")
        threading.Thread(target=handle_command, args=(content,), daemon=True).start()


def main() -> None:
    os.makedirs(CFG["inbox_dir"], exist_ok=True)
    os.makedirs(CFG["outbox_dir"], exist_ok=True)
    threading.Thread(target=watch_outbox, daemon=True).start()
    port = int(CFG.get("port", 8080))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    log(f"服务已启动 http://0.0.0.0:{port}/wecom/callback")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log(traceback.format_exc())
        raise
