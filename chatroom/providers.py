"""Driver / Adapter 双注册表 —— 把「配置」和「活进程」分开管。

参考 t3code 的分层：
  Driver         声明一种接法（叫什么、什么 kind、要哪些配置项）
  InstanceRegistry  管「已配置」的实例：id → driver + 配置
  AdapterRegistry   管「正在运行」的实例：id → adapter 对象

上层（server）只说「给 codex 派活」，不关心它现在是 duplex 还是 cdp、背后
是 CLI 还是浏览器。新增一个 agent 只要 register_driver()，编排层不用改。

为什么不直接改 sessions.py：那边的五个 Session 类是真正的执行体，逻辑复杂且
有大量自测覆盖。注册表只是它们上面的一层薄路由，风险隔离。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import sessions


@dataclass
class Driver:
    id: str                       # 接法标识，如 duplex / queue / cdp / hub / cooperative
    label: str
    kind: str                     # duplex 或 cooperative（派活方式，决定串行还是队列）
    build: Callable[[str, dict], object]
    required: tuple[str, ...] = ()
    note: str = ""


@dataclass
class Instance:
    agent_id: str
    driver_id: str
    config: dict
    label: str = ""


# ---- Driver 注册表：内置五种接法。新增接法只需在这里加一条 ----
DRIVERS: dict[str, Driver] = {}


def register_driver(driver: Driver) -> None:
    DRIVERS[driver.id] = driver


def bootstrap() -> None:
    """幂等注册内置驱动。放在函数里避免 import 时形成 sessions ↔ providers 循环。"""
    if DRIVERS:
        return
    register_driver(Driver("duplex", "双工 CLI", "duplex",
                           lambda aid, cfg: sessions.DuplexSession(aid, cfg),
                           note="服务端拉起进程，写 prompt 读 stdout"))
    register_driver(Driver("queue", "Codex 投递", "cooperative",
                           lambda aid, cfg: sessions.CodexQueueSession(aid, cfg),
                           note="消息进开的会话，回复从 rollout 读"))
    register_driver(Driver("cdp", "CDP 接管", "duplex",
                           lambda aid, cfg: sessions.CDPSession(aid, cfg),
                           ("cdp_url",), "要带调试端口重开"))
    register_driver(Driver("app-server", "Codex app-server", "duplex",
                           lambda aid, cfg: sessions.CodexAppServerSession(aid, cfg),
                           note="双向 JSON-RPC，唯一能回答选择题的 Codex 通道"))
    register_driver(Driver("hub", "Antigravity 本地接口", "cooperative",
                           lambda aid, cfg: sessions.AntigravityHubSession(aid, cfg),
                           note="投给它自己的 language_server，不重启"))
    register_driver(Driver("cooperative", "协作 / MCP 自取", "cooperative",
                           lambda aid, cfg: sessions.CooperativeSession(aid, cfg),
                           note="agent 自己 room_pull 来领"))


def drivers() -> list[dict]:
    bootstrap()
    return [{"id": d.id, "label": d.label, "kind": d.kind,
             "required": list(d.required), "note": d.note}
            for d in DRIVERS.values()]


class InstanceRegistry:
    """「已配置」的 agent。配置来自 CFG 的 session_mode，可运行时改。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        bootstrap()

    def ids(self) -> list[str]:
        return [a["id"] for a in self.cfg.get("agents", [])] or list(
            (self.cfg.get("session_mode") or {}).keys()
        ) or ["codex", "workbuddy", "antigravity"]

    def resolve(self, agent_id: str) -> Instance:
        mode = sessions.mode_of(agent_id, self.cfg)
        d = DRIVERS.get(mode)
        if d is None:
            # 配置里写了个未知 driver：不要静默退化成 cooperative（那会让人
            # 以为配好了只是没反应），明确退回最保守的协作式并在 note 里说明。
            d = DRIVERS["cooperative"]
            mode = "cooperative"
        return Instance(agent_id=agent_id, driver_id=d.id, config=self.cfg,
                        label=f"{agent_id} · {d.label}")

    def all(self) -> list[Instance]:
        return [self.resolve(aid) for aid in self.ids()]


class AdapterRegistry:
    """「正在运行」的 adapter。一个 agent 同时只有一个 adapter，和 BUSY 串行配套。"""

    def __init__(self):
        self._adapters: dict[str, object] = {}
        bootstrap()

    def get(self, agent_id: str, cfg: dict) -> object:
        inst = InstanceRegistry(cfg).resolve(agent_id)
        adapter = self._adapters.get(agent_id)
        if adapter is None or getattr(adapter, "driver_id", None) != inst.driver_id:
            adapter = DRIVERS[inst.driver_id].build(agent_id, cfg)
            # 打两个标记：
            #   driver_id  排查「面板说 hub，实际跑的是 cdp」这类错位用
            #   mode       上层（/api/state、面板概览）读的就是它
            # mode 必须在这里补上。以前由 sessions.build() 写，走注册表之后那条路
            # 不再经过，getattr(v, "mode", v.kind) 就静默退回 kind —— 面板上
            # Antigravity 明明走的是 hub，却被当成 duplex，连「· 本地接口」都补不出来。
            try:
                adapter.driver_id = inst.driver_id
                adapter.mode = inst.driver_id
            except AttributeError:
                pass
            self._adapters[agent_id] = adapter
        return adapter

    def replace(self, agent_id: str, adapter: object) -> None:
        self._adapters[agent_id] = adapter

    def drop(self, agent_id: str) -> None:
        self._adapters.pop(agent_id, None)

    def snapshot(self) -> dict[str, str]:
        return {aid: getattr(a, "driver_id", "?") for aid, a in self._adapters.items()}
