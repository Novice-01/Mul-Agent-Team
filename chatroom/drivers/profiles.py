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
        # 「等你选」的卡片：未作答时带 --waiting。选项按 ask_click 抓文字，
        # 用户在远端点了哪个就按顺序点回去（见 cdp._read_ask）。
        "ask": ".ask-user-question--waiting",
        "ask_click": 'button,[role="button"]',
        "settle": 1.5,
        "poll": 0.4,
        "timeout": 1800,
    },
}


# 探测脚本最爱挑中的几类「长得像正文」的容器：整页外壳、折叠条、
# 「查看更多」行。它们有文字、也在会话列里，但里面装的是按钮和时间戳，
# 拿它做差分只会读到 0 字或者半截旧文。
NOT_CONTENT = ("conversation-page-chrome", "show-more", "collapse", "toolbar", "loading")


def is_page_wide(sel: str | None) -> bool:
    s = (sel or "").strip().lower()
    if s in PAGE_WIDE:
        return True
    return any(tag in s for tag in NOT_CONTENT)


def sanitize_draft(draft: dict) -> tuple[dict, list[str]]:
    """探测结果写回配置前先消毒：整页容器、空选择器一律不写。

    探测脚本（probe.suggest / cdp_bind.takeover / 面板「扫描并写入」）拿不准时
    会退回页面级容器或空字符串。这两个值一旦落进 `drivers.<agent>`：
    `reply` 是整页 → 差分读到的是页面重排；`user_msg` 是空 → 不走位置锚定，
    退回整页差分。合起来就是「问 A 答 B」。

    所以这里不判断「谁更准」，只拦「一定不能用」：把这类值丢掉，让原来的
    好值留着。返回（消毒后的 draft，被丢掉的键说明）。
    """
    out: dict = {}
    dropped: list[str] = []
    for k, v in (draft or {}).items():
        if k == "reply" and is_page_wide(v):
            dropped.append(f"{k}（整页容器：{v or '空'}）")
            continue
        if k in ("reply", "user_msg", "input", "send") and not str(v or "").strip():
            dropped.append(f"{k}（空值）")
            continue
        out[k] = v
    return out, dropped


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
    # 探测脚本把自己那份 300 秒默认值一起写回来过，长任务（发版、跑测试）
    # 常常十分钟起步，300 秒一到就落库成「没有读到回复」。低于 10 分钟一律
    # 当成事故值抬回去，用户真想调小可以在面板里改成更大的数再自己降。
    try:
        t = float(cur.get("timeout") or 0)
    except (TypeError, ValueError):
        t = 0.0
    if 0 < t < 600:
        cur["timeout"] = prof.get("timeout", 1800)
        changed.append("timeout")
    return cur, changed
def merge_driver(old: dict, new: dict, force: bool = False) -> tuple[dict, list[str]]:
    """把探测结果并进已有配置：只补空位，不覆盖调好的值。

    整段替换是事故源头——跑一次 --write，手调过的 reply / user_msg 就被
    猜出来的「页面容器」冲掉，之后整页差分把上一轮的答复当成本轮的
    （2026-12-03 的问 A 答 B）。猜出来的东西只在原来的键是空的时候才写，
    除非显式 --force。整页容器连空位都不填：填了比空着更糟。
    """
    out = dict(old or {})
    kept: list[str] = []
    for k, v in new.items():
        if k == "reply" and is_page_wide(v):
            kept.append(f"{k}（整页容器，忽略）")
            continue
        if force or out.get(k) in (None, "", [], {}):
            out[k] = v
        else:
            kept.append(k)
    return out, kept


