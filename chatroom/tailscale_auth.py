"""用 Tailscale 的 tailnet 身份鉴权，替代（或叠加）共享 token。

原理：服务端本机跑着 Tailscale 客户端，``tailscale status --json`` 里有所有
peer 的 IP 和登录名。手机从 tailnet IP（100.x / fd7a:...）连过来时，
拿对端 IP 查一下是谁，就能确认「这是我自己登录的设备」。

不调用 ``tailscale whois`` 的每个请求一次进程：那太慢。缓存整个 peer 列表
几秒，配置可改。查不到 / 命令失败一律拒绝（fail closed），不猜。
"""

from __future__ import annotations

import ipaddress
import json
import subprocess
import threading
import time
from typing import Callable, Iterable


class TailscaleAuth:
    """把对端 IP 映射到 tailnet 登录名；查不到返回 None。"""

    def __init__(
        self,
        cmd: str = "tailscale",
        allowed_users: Iterable[str] = (),
        cache_seconds: float = 10.0,
        runner: Callable[[list[str]], str] | None = None,
    ) -> None:
        self.cmd = cmd
        self.allowed_users = {str(u).strip().lower() for u in allowed_users if str(u).strip()}
        self.cache_seconds = max(0.0, float(cache_seconds))
        # 注入 runner 是为了自测：塞一段假 JSON 进来，不用真的装 Tailscale
        self._runner = runner or self._real_runner
        self._lock = threading.Lock()
        self._peers: dict[str, str] = {}
        self._self = ""
        self._fetched = 0.0
        self._last_error = ""

    # ------------------------------------------------------------ 配置
    def configure(self, cmd: str, allowed_users: Iterable[str], cache_seconds: float) -> None:
        with self._lock:
            self.cmd = cmd or "tailscale"
            self.allowed_users = {str(u).strip().lower() for u in allowed_users if str(u).strip()}
            self.cache_seconds = max(0.0, float(cache_seconds))
            self._fetched = 0.0  # 下次请求立刻重读，配置变了马上生效

    @property
    def last_error(self) -> str:
        return self._last_error

    # ------------------------------------------------------------ 查询
    def _real_runner(self, args: list[str]) -> str:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "tailscale failed").strip()[:200])
        return proc.stdout

    def _refresh(self) -> None:
        now = time.monotonic()
        if now - self._fetched < self.cache_seconds:
            return
        try:
            data = json.loads(self._runner([self.cmd, "status", "--json"]))
        except Exception as exc:  # 没装 / 没登录 / JSON 坏了 —— 都算查不到
            self._peers = {}
            self._last_error = str(exc)[:200]
        else:
            peers: dict[str, str] = {}
            users = data.get("User") or {}
            # `tailscale status --json` 里 Peer 是 **对象**（nodekey -> peer），
            # 不是数组。曾经按数组迭代，拿到的是 key 字符串，全被 isinstance
            # 挡掉，于是 _peers 永远是空的：auth.mode=tailscale / both 的
            # tailnet 身份分支一次都没生效过，所有请求都 fall through 到 token。
            raw_peers = data.get("Peer") or {}
            entries = raw_peers.values() if isinstance(raw_peers, dict) else raw_peers
            for peer in entries:
                if not isinstance(peer, dict):
                    continue
                # 字段名也对不上：peer 里是 UserID（数字），登录名要去 User 表查；
                # 地址字段是 TailscaleIPs，不是 Addresses。
                login = users.get(str(peer.get("UserID")), {})
                user = str(login.get("LoginName") or "").strip()
                if not user:
                    continue
                for addr in peer.get("TailscaleIPs") or peer.get("Addresses") or []:
                    key = self._key(str(addr))
                    if key:
                        peers[key] = user
            self._peers = peers
            myself = data.get("Self") or {}
            uid = myself.get("UserID")
            self._self = str(users.get(str(uid), {}).get("LoginName") or "") if uid else ""
            self._last_error = ""
        self._fetched = now

    @staticmethod
    def _key(addr: str) -> str:
        """规范化 IP 字符串：IPv6 的写法五花八门，比字符串不如比地址对象。"""
        try:
            return str(ipaddress.ip_address(addr.split("%")[0].strip()))
        except ValueError:
            return ""

    def identify(self, host: str) -> str | None:
        """返回这个 IP 对应的 tailnet 登录名；不在名单里返回 None。"""
        ip = self._key(host or "")
        if not ip:
            return None
        with self._lock:
            self._refresh()
            user = self._peers.get(ip)
        if not user:
            return None
        user = user.lower()
        if self.allowed_users and user not in self.allowed_users:
            return None
        return user

    def is_trusted(self, host: str) -> bool:
        return self.identify(host) is not None

    def self_login(self) -> str:
        """本机自己的 tailnet 登录邮箱，给面板显示用。"""
        with self._lock:
            self._refresh()
            return self._self
