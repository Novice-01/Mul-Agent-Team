"""验证 Driver/Adapter 双注册表：配置与活实例分离、切换驱动自动重建。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import providers

CFG = {
    "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cdp"},
    "sessions": {"antigravity": {"id": "thread-1"}},
}

# codex 的通道现在自动判定「能双向就双向」（见 sessions.mode_of）。
# 断言不能跟着这台机器装没装 codex 变，所以前半段先把结论钉死。
os.environ["AGENTROOM_CODEX_CHANNEL"] = "queue"


def main():
    providers.bootstrap()
    ds = {d["id"]: d for d in providers.drivers()}
    assert set(("duplex", "queue", "cdp", "hub", "cooperative")) <= set(ds)
    print("[1/7] 五种内置驱动注册 OK")

    reg = providers.InstanceRegistry(CFG)
    assert reg.resolve("codex").driver_id == "duplex"
    assert reg.resolve("workbuddy").driver_id == "cooperative"
    # antigravity: cdp 但 hub 可用 + 有绑定会话 → mode_of 会判成 hub
    print("[2/7] 实例按配置解析驱动 OK:", [(i.agent_id, i.driver_id) for i in reg.all()])

    adapters = providers.AdapterRegistry()
    a1 = adapters.get("codex", CFG)
    a2 = adapters.get("codex", CFG)
    assert a1 is a2, "同一个 agent 不该反复建 adapter"
    assert getattr(a1, "driver_id", "") == "duplex"
    # mode 是上游（/api/state、面板概览）唯一读的字段。注册表刚接过来时漏了它，
    # getattr(v, "mode", v.kind) 就静默退回 kind，界面把 hub 当 duplex 显示。
    assert getattr(a1, "mode", "") == "duplex", getattr(a1, "mode", None)
    print("[3/7] adapter 复用 OK")

    # 改配置让驱动变化，再 get 必须换 adapter（否则面板和实际对不上）
    cfg2 = dict(CFG)
    cfg2["session_mode"] = {"codex": "queue"}
    a3 = adapters.get("codex", cfg2)
    assert a3 is not a1, "驱动变了 adapter 没换"
    assert getattr(a3, "driver_id", "") == "queue"
    assert getattr(a3, "mode", "") == "queue", "换了驱动，mode 没跟着换"
    print("[4/7] 驱动切换后 adapter 重建 OK")

    adapters.drop("codex")
    assert "codex" not in adapters.snapshot()
    print("[5/7] adapter 销毁 OK")

    # 6：能双向就双向，不用人去改配置。
    # 配置明写着 queue，但机器上的 codex 认 app-server → 真正走 app-server。
    # 这就是「派活时要能答审批」的全部开关——它不该是一个人肉开关。
    del os.environ["AGENTROOM_CODEX_CHANNEL"]
    cfg_auto = {"session_mode": {"codex": "queue"},
                "app_server_cmd": ["/bin/echo", "fake-app-server"]}
    assert providers.InstanceRegistry(cfg_auto).resolve("codex").driver_id == "app-server", \
        "配置写 queue，但 app-server 可用时应自动走 app-server"
    print("[6/7] 无需改配置：app-server 可用即自动双向 OK")

    # 7：探不到就退回配置那条，并把原因留下——否则用户只看到「没有选择题」。
    import sessions
    cfg_old = {"session_mode": {"codex": "queue"},
               "codex_cmd": ["codex-not-installed", "exec", "{prompt}"]}
    assert sessions.mode_of("codex", cfg_old) == "queue"
    assert "没找到" in sessions.CODEX_FALLBACK_WHY or sessions.CODEX_FALLBACK_WHY, \
        sessions.CODEX_FALLBACK_WHY
    print("[7/7] codex 没有 app-server 子命令 → 退回投递，原因：", sessions.CODEX_FALLBACK_WHY)

    print("providers selftest: ALL PASS")


if __name__ == "__main__":
    main()
