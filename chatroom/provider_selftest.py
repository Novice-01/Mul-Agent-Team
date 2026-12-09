"""验证 Driver/Adapter 双注册表：配置与活实例分离、切换驱动自动重建。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import providers

CFG = {
    "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cdp"},
    "sessions": {"antigravity": {"id": "thread-1"}},
}

# 前几步测的是注册表机制，不该被 codex 的真实通道左右：用硬开关把它钉在
# 投递，结论才是确定的。codex 恒走 app-server 这件事在第 6 步单独验。
os.environ["AGENTROOM_CODEX_CHANNEL"] = "queue"


def main():
    providers.bootstrap()
    ds = {d["id"]: d for d in providers.drivers()}
    assert set(("duplex", "queue", "cdp", "hub", "cooperative")) <= set(ds)
    print("[1/7] 五种内置驱动注册 OK")

    reg = providers.InstanceRegistry(CFG)
    assert reg.resolve("codex").driver_id == "queue"      # 被硬开关钉在投递
    assert reg.resolve("workbuddy").driver_id == "cooperative"
    # antigravity: cdp 但 hub 可用 + 有绑定会话 → mode_of 会判成 hub
    print("[2/7] 实例按配置解析驱动 OK:", [(i.agent_id, i.driver_id) for i in reg.all()])

    adapters = providers.AdapterRegistry()
    a1 = adapters.get("codex", CFG)
    a2 = adapters.get("codex", CFG)
    assert a1 is a2, "同一个 agent 不该反复建 adapter"
    assert getattr(a1, "driver_id", "") == "queue"
    # mode 是上游（/api/state、面板概览）唯一读的字段。注册表刚接过来时漏了它，
    # getattr(v, "mode", v.kind) 就静默退回 kind，界面把 hub 当 duplex 显示。
    assert getattr(a1, "mode", "") == "queue", getattr(a1, "mode", None)
    print("[3/7] adapter 复用 OK")

    # 同一个 agent 换通道 → adapter 必须换（否则面板和实际对不上）。
    # 松掉硬开关，codex 回到它唯一的真通道 app-server。
    os.environ.pop("AGENTROOM_CODEX_CHANNEL", None)
    cfg2 = dict(CFG)
    cfg2["session_mode"] = {"codex": "queue"}
    a3 = adapters.get("codex", cfg2)
    assert a3 is not a1, "驱动变了 adapter 没换"
    assert getattr(a3, "driver_id", "") == "app-server"
    assert getattr(a3, "mode", "") == "app-server", "换了驱动，mode 没跟着换"
    print("[4/7] 驱动切换后 adapter 重建 OK")

    adapters.drop("codex")
    assert "codex" not in adapters.snapshot()
    print("[5/7] adapter 销毁 OK")

    # 6：codex 只剩一条通道 —— app-server。queue 不是「另一种选法」，是缺了
    # 审批的降级，所以配置里写什么都不该把它改判回去。能不能跑起来由
    # codex_app_server.verify 在接管/派活时真起一次判定，当场报错。
    cfg_any = {"session_mode": {"codex": "queue"},
               "codex_cmd": ["codex-not-installed", "exec", "{prompt}"]}
    assert providers.InstanceRegistry(cfg_any).resolve("codex").driver_id == "app-server", \
        "codex 恒走 app-server：配置写 queue 也不该改判回去"
    print("[6/7] codex 恒走 app-server（不因配置/安装状况改判）OK")

    # 7：AGENTROOM_CODEX_CHANNEL 是唯一的硬开关，只给自测和诊断用。
    os.environ["AGENTROOM_CODEX_CHANNEL"] = "queue"
    try:
        import sessions
        assert sessions.mode_of("codex", cfg_any) == "queue"
    finally:
        os.environ.pop("AGENTROOM_CODEX_CHANNEL", None)
    print("[7/7] AGENTROOM_CODEX_CHANNEL=queue 可强制投递（自测/诊断）OK")

    print("providers selftest: ALL PASS")


if __name__ == "__main__":
    main()
