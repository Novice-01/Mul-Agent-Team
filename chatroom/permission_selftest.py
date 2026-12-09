"""验证权限模式的四档行为与 push 特例。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import permissions as P


def main():
    dangerous = "帮我 rm -rf dist/_dmg 重新打包"
    edit = "把 main.py 里的常量改成 42"
    push = "git push origin main"
    safe = "帮我看看 README 写了什么"

    assert P.normalize(None) == "supervised"
    assert P.normalize("AUTO_EDITS") == "auto_edits"
    assert P.normalize("nonsense") == "supervised"
    print("[1/5] mode 归一化 OK")

    blocked, reason = P.should_block(dangerous, "supervised")
    assert blocked and reason, (blocked, reason)
    blocked, _ = P.should_block(dangerous, "full")
    assert not blocked
    print("[2/5] supervised 拦、full 放行 OK")

    blocked, _ = P.should_block(edit, "supervised")
    assert blocked
    blocked, _ = P.should_block(edit, "auto_edits")
    assert not blocked, "auto_edits 该自动批准编辑"
    print("[3/5] auto_edits 只放编辑 OK")

    blocked, reason = P.should_block(push, "full")
    assert blocked and "hook" in reason, (blocked, reason)
    meta = P.approval_message(push, reason, "codex", "full")
    assert meta["once"] is True
    print("[4/5] git push 在 full 下也每次问 OK")

    blocked, _ = P.should_block(safe, "supervised")
    assert not blocked
    assert P.for_agent({"require_approval": False}, "codex") == "full"
    assert P.for_agent({"permission_modes": {"codex": "auto"}}, "codex") == "auto"
    assert P.for_agent({}, "codex") == "supervised"
    print("[5/5] 安全指令放行 + 老配置兼容 OK")

    print("permission selftest: ALL PASS")


if __name__ == "__main__":
    main()
