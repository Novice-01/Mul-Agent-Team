"""产物存储：文件落盘，元数据进 SQLite，消息里只带 id。

为什么不放进 WS 帧：单帧默认 1MB 上限，重连时 bootstrap 会把历史消息重放一遍，
一个 5MB 的 zip 会反复传；手机也没必要为一个自己没点开的文件付内存。

文件本体用 id 当磁盘名（不让用户提供的文件名碰文件系统），
原始名字只作为展示用，且要去掉路径分隔符和控制字符。
"""

from __future__ import annotations

import mimetypes
import os
import re
import time
import uuid

import db

MAX_BYTES = 50 * 1024 * 1024          # 单个产物上限
DIR = os.environ.get("CHATROOM_ARTIFACTS") or os.path.join(
    os.path.dirname(os.path.abspath(db.DB_PATH)), "artifacts"
)

# 只有这些类型允许内联预览。HTML/SVG 一律不内联——agent 输出里带脚本会直接变成 XSS。
INLINE_TYPES = ("text/plain", "application/json", "text/markdown", "text/csv")


def safe_name(name: str) -> str:
    """展示用的名字：不保留任何路径信息，也不留控制字符。"""
    base = os.path.basename(str(name or "artifact")).strip()
    base = re.sub(r"[\x00-\x1f\x7f]", "", base)
    base = re.sub(r'[\\/:*?"<>|]', "_", base)
    return base[:180] or "artifact"


def save(data: bytes, name: str, kind: str = "upload",
         task_id: str | None = None, agent_id: str | None = None,
         mime: str | None = None) -> dict:
    if not isinstance(data, bytes):
        raise ValueError("产物内容必须是字节")
    if len(data) > MAX_BYTES:
        raise ValueError(f"产物太大：{len(data)} 字节，上限 {MAX_BYTES}")

    aid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    display = safe_name(name)
    mime = mime or mimetypes.guess_type(display)[0] or "application/octet-stream"
    disk = aid + ".bin"

    os.makedirs(DIR, exist_ok=True)
    full = os.path.join(DIR, disk)
    with open(full, "wb") as f:
        f.write(data)
    meta = {
        "id": aid, "ts": time.time(), "name": display, "mime": mime,
        "size": len(data), "kind": kind, "task_id": task_id or None,
        "agent_id": agent_id or None, "path": disk,
    }
    try:
        db.add_artifact(meta)
    except Exception:
        try:
            os.remove(full)
        except OSError:
            pass
        raise
    return {k: v for k, v in meta.items() if k != "path"}


def get(aid: str) -> dict | None:
    return db.get_artifact(aid)


def file_path(aid: str) -> str | None:
    """只接受库里登记的 id，不让路径参数跑到目录外面去。"""
    meta = db.get_artifact(aid)
    if not meta:
        return None
    full = os.path.join(DIR, meta["path"])
    if os.path.isfile(full):
        return full
    return None


def readable(aid: str) -> str | None:
    """小文本产物的预览正文。超过 64KB 不读，免得把接口撑爆。"""
    meta = db.get_artifact(aid)
    if not meta or meta["mime"] not in INLINE_TYPES or meta["size"] > 64 * 1024:
        return None
    path = file_path(aid)
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
