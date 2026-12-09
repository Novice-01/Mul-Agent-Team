"""验证 Driver/Adapter 双注册表：配置与活实例分离、切换驱动自动重建。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import providers

CFG = {
    "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cdp"},
    "sessions": {"antigravity": {"id": "thread-1"}},
}


def main():
    providers.bootstrap()
    ds = {d["id"]: d for d in providers.drivers()}
    assert set(("duplex", "queue", "cdp", "hub", "cooperative")) <= set(ds)
    print("[1/5] 五种内置驱动注册 OK")

    reg = providers.InstanceRegistry(CFG)
    assert reg.resolve("codex").driver_id == "duplex"
    assert reg.resolve("workbuddy").driver_id == "cooperative"
    # antigravity: cdp 但 hub 可用 + 有绑定会话 → mode_of 会判成 hub
    print("[2/5] 实例按配置解析驱动 OK:", [(i.agent_id, i.driver_id) for i in reg.all()])

    adapters = providers.AdapterRegistry()
    a1 = adapters.get("codex", CFG)
    a2 = adapters.get("codex", CFG)
    assert a1 is a2, "同一个 agent 不该反复建 adapter"
    assert getattr(a1, "driver_id", "") == "duplex"
    # mode 是上游（/api/state、面板概览）唯一读的字段。注册表刚接过来时漏了它，
    # getattr(v, "mode", v.kind) 就静默退回 kind，界面把 hub 当 duplex 显示。
    assert getattr(a1, "mode", "") == "duplex", getattr(a1, "mode", None)
    print("[3/5] adapter 复用 OK")

    # 改配置让驱动变化，再 get 必须换 adapter（否则面板和实际对不上）
    cfg2 = dict(CFG)
    cfg2["session_mode"] = {"codex": "queue"}
    a3 = adapters.get("codex", cfg2)
    assert a3 is not a1, "驱动变了 adapter 没换"
    assert getattr(a3, "driver_id", "") == "queue"
    assert getattr(a3, "mode", "") == "queue", "换了驱动，mode 没跟着换"
    print("[4/5] 驱动切换后 adapter 重建 OK")

    adapters.drop("codex")
    assert "codex" not in adapters.snapshot()
    print("[5/5] adapter 销毁 OK")

    print("providers selftest: ALL PASS")


if __name__ == "__main__":
    main()
