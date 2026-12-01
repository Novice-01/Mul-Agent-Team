"""生成 config.json：随机 token、探测可用端口、确定工作目录。

install.bat 会调用它；也可以单独跑：
    python init_config.py
    python init_config.py --workdir D:\\work --port 8090
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket

BASE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE = os.path.join(BASE, "config.example.json")
# 打包成桌面软件时配置放在用户数据目录（见 server-mac / server-win），
# 所以这里要认 CHATROOM_CONFIG，不能写死在代码目录里。
TARGET = os.environ.get("CHATROOM_CONFIG") or os.path.join(BASE, "config.json")


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port(start: int = 8090, tries: int = 40) -> int:
    for p in range(start, start + tries):
        if port_free(p):
            return p
    return start


# 桌面版 Codex 自带 CLI，但不一定在 PATH 里（macOS 上尤其常见）。
_APP_CANDIDATES = [
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    "/Applications/Codex.app/Contents/Resources/codex-cli/bin/codex",
    os.path.expanduser("~/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"),
]


def codex_hint() -> str:
    path = shutil.which("codex")
    if not path:
        for cand in _APP_CANDIDATES:
            if os.path.exists(cand):
                return cand
        return "codex"
    return path.replace("\\", "/")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", default=os.path.join(BASE, "work"))
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--force", action="store_true", help="覆盖已存在的 config.json")
    args = ap.parse_args()

    if os.path.exists(TARGET) and not args.force:
        print(f"config.json 已存在，跳过（要重建加 --force）")
        return

    with open(EXAMPLE, encoding="utf-8") as f:
        cfg = json.load(f)

    token = secrets.token_urlsafe(24)
    port = args.port or pick_port(8090)
    workdir = os.path.abspath(args.workdir)
    os.makedirs(workdir, exist_ok=True)

    cfg["token"] = token
    cfg["port"] = port
    cfg["workdir"] = workdir.replace("\\", "/")
    cfg["codex_cmd"] = [codex_hint(), "exec", "{prompt}"]

    with open(TARGET, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

    print("已生成 config.json")
    print(f"  端口     : {port}")
    print(f"  工作目录 : {workdir}")
    print(f"  访问口令 : {token}")
    print()
    print(f"  电脑上打开 : http://127.0.0.1:{port}/?token={token}")
    print(f"  手机上打开 : https://<你的隧道地址>/?token={token}")


if __name__ == "__main__":
    main()
