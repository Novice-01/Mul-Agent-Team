"""把正文里的图片，变成手机上真能看见的一张图。

agent 贴图的方式五花八门：

    ![](/Users/me/shot.png)           本机绝对路径
    ![](file:///Users/me/a.png)       file URI
    ![](https://example.com/a.png)    网络图
    ![](chart.png)                    相对它自己的工作目录
    ![](data:image/png;base64,...)    内联

手机上没有这台电脑的文件系统，也没有「相对路径」的基准，所以前两种（也是最
常见的两种——截图、matplotlib 出图）只有服务端能读。这个模块就是那只手：
收到原始的 src，返回字节和 mime。

安全边界写在 load 里，不写在调用方：只回图片（按文件头认，不信扩展名）、
只回一个上限之内、只认 http/https 两种协议。别的路径读不了——即使有人拿着
token 来试，它也只能拿到图。
"""

from __future__ import annotations

import base64
import os
import urllib.parse
import urllib.request

from artifacts import IMAGE_TYPES, sniff_mime

MAX_BYTES = 8 * 1024 * 1024        # 手机看图，8MB 足够；再大就不是「看一眼」了
TIMEOUT = 12.0
UA = "AgentRoom/2.6 media"
# 相对路径的兜底基准：agent 的工作目录在配置里，但图片常落在房间自己的 work/
# 下面（产物、临时出图）。两个都试，先配置后房间。
BASE = os.path.dirname(os.path.abspath(__file__))


def _check(data: bytes) -> tuple[bytes, str]:
    """只放行图片。按文件头认，扩展名只作兜底——agent 传的图经常没后缀。"""
    if not data:
        raise ValueError("图片是空的")
    if len(data) > MAX_BYTES:
        raise ValueError(f"图片太大：{len(data)} 字节")
    mime = sniff_mime(data)
    if not mime:
        raise ValueError("这不是一张图（文件头不认）")
    if mime not in IMAGE_TYPES:
        raise ValueError(f"不支持的图片格式：{mime}")
    return data, mime


def _as_path(src: str, workdir: str) -> str | None:
    """把 markdown 里的地址解释成一个本机路径；解释不了返回 None。"""
    s = src.strip()
    if s.startswith("file://"):
        # file:///Users/a%20b/x.png → /Users/a b/x.png
        u = urllib.parse.urlparse(s)
        s = urllib.request.url2pathname(u.path)
    else:
        # 普通路径里的空格也常被写成 %20（markdown 链接里必须转义）
        s = urllib.parse.unquote(s)
    s = os.path.expanduser(s)
    if not s:
        return None
    if os.path.isabs(s):
        return s
    # 相对路径：先按 agent 的工作目录，再按房间自己的 work/
    for root in (workdir, os.path.join(BASE, "work"), BASE):
        if not root:
            continue
        p = os.path.normpath(os.path.join(os.path.expanduser(root), s))
        if os.path.isfile(p):
            return p
    return None


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        # 先看声明长度，能省一次下载；超了直接拒，不把内存吃满
        try:
            declared = int(r.headers.get("Content-Length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_BYTES:
            raise ValueError(f"图片太大：{declared} 字节")
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"图片太大：超过 {MAX_BYTES} 字节")
    return data


def load(src: str, workdir: str = "") -> tuple[bytes, str]:
    """src → (字节, mime)。读不到或不许读都抛 ValueError，调用方转 404。"""
    s = (src or "").strip()
    if not s:
        raise ValueError("没有图片地址")

    if s.startswith("data:"):
        head, _, payload = s.partition(",")
        if ";base64" not in head:
            raise ValueError("只认 base64 的 data URI")
        try:
            raw = base64.b64decode(payload, validate=True)
        except Exception as exc:
            raise ValueError(f"data URI 解不开：{exc}") from exc
        return _check(raw)

    low = s.lower()
    if low.startswith(("http://", "https://")):
        try:
            return _check(_fetch(s))
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"取不到这张图：{exc}") from exc

    # 还剩两种：绝对路径、相对路径。ftp:// 之类一律当路径处理会读不到，报错即可。
    # file:// 不在此列——它本来就是一个本地路径，交给 _as_path 还原。
    if "://" in s and not low.startswith("file://"):
        raise ValueError(f"不支持的地址：{s.split('://')[0]}://")

    path = _as_path(s, workdir)
    if not path:
        raise ValueError(f"找不到这个文件：{s}")
    if not os.path.isfile(path):
        raise ValueError(f"找不到这个文件：{s}")
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise ValueError(f"图片太大：{os.path.getsize(path)} 字节")
        with open(path, "rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"读不了这个文件：{exc}") from exc
    return _check(data)


def guess_name(src: str) -> str:
    """给浏览器/系统一个像样的下载名，只用于显示。"""
    base = os.path.basename(urllib.parse.urlparse(src or "").path or "image")
    return base or "image"
