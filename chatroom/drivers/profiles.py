"""已知应用的驱动配置档，以及「配置被猜坏」时的自愈。

为什么需要这一层：`drivers.autodiscover --write` 是整段替换，猜出来的
选择器会把手调过的那份冲掉（2026-12-03 01:19 那次重启后，reply 变回
`div.conversation-page-chrome`、user_msg 变空，于是整页差分把上一轮的
答复当成这一轮的，问 A 答 B）。

自愈只做两件事：
  1. reply 落在「页面级容器」上、或者压根是空的 → 换回该应用的正文选择器；
  2. user_msg 空着 → 补上（没有用户气泡就没法锚定，只能整段差分）。
其余键只在缺失时补，不覆盖用户自己调过的值——猜不准的东西不要动。
"""

from __future__ import annotations

# 命中这些就等于「整页」，读到的是时间戳、工具栏、历史消息的大杂烩。
# 拿它做差分，任何一次重排都会冒出一堆「新文字」。
PAGE_WIDE = {
    "", "body", "html", "#root", "#app", "#__next",
    "div.conversation-page-chrome",
}

PROFILES = {
    "workbuddy": {
        "input": 'div[contenteditable="true"]',
        "send": "div.cr-input-toolbar__send",
        "reply": "[data-assistant-content]",
        "user_msg": "div.cr-self-message",
        "busy": ".cr-send-button--stop",
        "skip_reply": [".cr-collapse"],
        "settle": 1.5,
        "poll": 0.4,
        "timeout": 300,
    },
}


def is_page_wide(sel: str | None) -> bool:
    return (sel or "").strip().lower() in PAGE_WIDE


def heal(agent_id: str, cfg: dict) -> tuple[dict, list[str]]:
    """返回（修正后的驱动配置，改了哪些键）。不动手调过的非空值。"""
    prof = PROFILES.get(agent_id)
    cur = dict(cfg or {})
    if not prof:
        return cur, []

    changed: list[str] = []
    if is_page_wide(cur.get("reply")):
        cur["reply"] = prof["reply"]
        changed.append("reply")
    if not (cur.get("user_msg") or "").strip():
        cur["user_msg"] = prof.get("user_msg", "")
        changed.append("user_msg")
    for k, v in prof.items():
        if k in ("reply", "user_msg"):
            continue
        if cur.get(k) in (None, "", [], {}):
            cur[k] = v
            changed.append(k)
    return cur, changed
