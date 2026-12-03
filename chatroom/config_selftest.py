"""配置自愈 / 自动发现合并的自测。

2026-12-03 的事故：`autodiscover --write` 把手调好的 reply 冲成整页容器
（`div.conversation-page-chrome`）、user_msg 冲成空，之后整页差分把上一轮
的答复当成本轮答案（问 A 答 B）。这里把两条防线钉住：

  1. `drivers.profiles.heal` 把整页容器换回真正的正文选择器；
  2. `drivers.autodiscover.merge_driver` 只补空位，不覆盖调过的值。

运行：python config_selftest.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from drivers import profiles  # noqa: E402
from drivers.autodiscover import merge_driver  # noqa: E402

OK = "✓"


def t1() -> None:
    bad = {"reply": "div.conversation-page-chrome", "user_msg": "", "settle": 3}
    fixed, changed = profiles.heal("workbuddy", bad)
    assert fixed["reply"] == "[data-assistant-content]", fixed["reply"]
    assert fixed["user_msg"] == "div.cr-self-message", fixed["user_msg"]
    assert fixed["settle"] == 3, "手调过的 settle 被覆盖了"
    assert "reply" in changed and "user_msg" in changed, changed
    print(f"{OK} [1/7] 整页容器 + 空 user_msg 被换回正文选择器，其它值不动")


def t2() -> None:
    good = {"reply": "[data-assistant-content]", "user_msg": "div.cr-self-message",
            "input": "#my-input", "send": "#my-send"}
    fixed, _ = profiles.heal("workbuddy", good)
    assert all(fixed[k] == v for k, v in good.items()), fixed
    again, changed = profiles.heal("workbuddy", fixed)
    assert again == fixed and changed == [], (again, changed)
    print(f"{OK} [2/7] 已有值一个不改；再跑一次什么都不动（自愈必须幂等）")


def t3() -> None:
    old = {"reply": "[data-assistant-content]", "user_msg": "div.cr-self-message"}
    new = {"reply": "div.conversation-page-chrome", "user_msg": "div.cr-self-message",
           "input": "div[contenteditable=\"true\"]", "send": "div.cr-input-toolbar__send"}
    merged, kept = merge_driver(old, new)
    assert merged["reply"] == "[data-assistant-content]", merged["reply"]
    assert merged["input"].startswith("div[contenteditable"), "空位应该被补上"
    assert any(k.startswith("reply") for k in kept), kept
    print(f"{OK} [3/7] 自动发现只补空位：手调的 reply 保住，缺的 input 补上")


def t4() -> None:
    merged, _ = merge_driver({"reply": "body"}, {"reply": "body"})
    assert merged["reply"] == "body"
    forced, _ = merge_driver({"reply": "x"}, {"reply": "y"}, force=True)
    assert forced["reply"] == "y", forced
    assert profiles.is_page_wide("") and profiles.is_page_wide("div.conversation-page-chrome")
    assert not profiles.is_page_wide("[data-assistant-content]")
    print(f"{OK} [4/7] --force 才会覆盖；整页容器的判定名单对得上")


def t5() -> None:
    draft = {"reply": "div.conversation-page-chrome", "user_msg": "", "input": "#i",
             "send": "#s", "settle": 1.5}
    clean, dropped = profiles.sanitize_draft(draft)
    assert "reply" not in clean and "user_msg" not in clean, clean
    assert clean["input"] == "#i" and clean["settle"] == 1.5, clean
    assert len(dropped) == 2, dropped
    ok, dropped2 = profiles.sanitize_draft(
        {"reply": "[data-assistant-content]", "user_msg": "div.cr-self-message"})
    assert not dropped2 and ok["user_msg"] == "div.cr-self-message", (ok, dropped2)
    print(f"{OK} [5/7] 探测值写回前消毒：整页容器与空选择器被拦下，好值原样放行")


def t6() -> None:
    # 面板上「只重新探测」会挑中「查看更多」这类行：有文字、也在会话列里，
    # 但装的不是正文。以前 sanitize 只拦整页容器，这个值就漏过去了，
    # 结果 reply 变成 div.conversation-show-more-row，读回 0 字。
    bad = {"reply": "div.conversation-show-more-row", "user_msg": "", "timeout": 300}
    fixed, changed = profiles.heal("workbuddy", dict(bad))
    assert fixed["reply"] == "[data-assistant-content]", fixed
    assert fixed["user_msg"] == "div.cr-self-message", fixed
    # 300 秒是探测脚本自带的默认值，会把发版这种十分钟的活儿腰斩
    assert fixed["timeout"] == 1800, fixed
    assert set(changed) >= {"reply", "user_msg", "timeout"}, changed
    print(f"{OK} [6/7] 「查看更多」行和 300 秒默认值都会被自愈改回来")


def t7() -> None:
    # 探测结果只能补空位：已经调好的 reply / timeout 一个字都不能被盖
    cur = {"reply": "[data-assistant-content]", "timeout": 1800, "user_msg": "div.cr-self-message"}
    draft = {"reply": "div.conversation-show-more-row", "timeout": 300, "input": "#x"}
    merged, kept = merge_driver(cur, draft)
    assert merged["reply"] == "[data-assistant-content]", merged
    assert merged["timeout"] == 1800, merged
    assert merged["input"] == "#x", merged
    assert any("reply" in k for k in kept) and "timeout" in kept, kept
    print(f"{OK} [7/7] 探测只补空位，reply / timeout 不会被顺手覆盖")


if __name__ == "__main__":
    for fn in (t1, t2, t3, t4, t5, t6, t7):
        fn()
    print("\n配置自愈验证通过。")
