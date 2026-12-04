"""回归：agent 停下来问「选哪个」时，要把题面推出去、等回答、再点回去。

关键有三条，缺一条这个功能就是假的：
1. 认出「停在选择上」——正文不动 + 卡片带 --waiting；
2. 等人回答的时间**不算进 timeout**，否则人在外面十分钟，任务早被判超时；
3. 答案回来后真的点到那个选项，然后接着读后面的正文。

直接跑：
    python3 drivers/ask_selftest.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import drivers.cdp as cdp_mod                        # noqa: E402
from drivers.cdp import CDPDriver                    # noqa: E402

FIRST = "先看了一下代码，" * 4                        # 问之前已经答出来的部分
REST = "按你选的方案改完了，一共动了三个文件。" * 4

ASK_AT = 2.0          # 第 2 秒弹出选择题
ANSWER_AFTER = 30.0   # 人 30 秒后才回（故意超过 timeout）
GROW_AT = 33.0        # 回完接着写
GROW_END = 38.0


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0


async def main() -> int:
    clock = Clock()
    cdp_mod.time.time = lambda: clock.t
    real_sleep = asyncio.sleep

    async def fake_sleep(d):
        clock.t += d

    cdp_mod.asyncio.sleep = fake_sleep
    try:
        sess = CDPDriver({
            "input": "#in", "send": "#send", "reply": "#reply",
            "poll": 0.4, "settle": 1.5, "timeout": 10,     # 故意只给 10 秒
            "busy": ".stop", "ask": ".ask-user-question--waiting",
            "ask_click": 'button,[role="button"]', "structured": False,
        })
        sess.ws = object()
        t0 = clock.t
        state = {"prompted": 0, "question": "", "options": [], "clicked": []}
        answered = {"at": 0.0}

        async def fake_eval(js):
            el = clock.t - t0
            if el < ASK_AT:
                return FIRST[: int(len(FIRST) * el / ASK_AT)]
            if el < GROW_AT:
                return FIRST                     # 停住：等人选
            if el < GROW_END:
                k = (el - GROW_AT) / (GROW_END - GROW_AT)
                return FIRST + REST[: int(len(REST) * k)]
            return FIRST + REST

        async def fake_read_ask():
            # 回了之后就当卡片消失（真机上会变成 --completed）
            if answered["at"] and clock.t >= answered["at"]:
                return None
            if (clock.t - t0) >= ASK_AT:
                return {"question": "选 A 还是 B？", "options": ["A 方案", "B 方案"]}
            return None

        async def fake_click(index):
            state["clicked"].append(index)
            answered["at"] = clock.t
            return True

        async def on_prompt(question, options):
            state["prompted"] += 1
            state["question"] = question
            state["options"] = list(options)
            clock.t += ANSWER_AFTER              # 人过一会儿才回
            return 1                             # 选「B 方案」

        async def noop(*a, **k):
            return None

        async def sent(*a, **k):
            return True

        async def still_generating():
            return (clock.t - t0) < GROW_END + 5

        sess.eval = fake_eval
        sess._wait_idle = noop
        sess._send_once = sent
        sess.read_markdown = noop
        sess._busy = still_generating
        sess._read_ask = fake_read_ask
        sess._click_option = fake_click

        text = await sess._ask("测试", None, on_prompt)

        assert state["prompted"] == 1, f"应当只问一次，实际 {state['prompted']} 次"
        assert state["question"] == "选 A 还是 B？", state["question"]
        assert state["options"] == ["A 方案", "B 方案"], state["options"]
        assert state["clicked"] == [1], f"应当点第 2 个选项，实际 {state['clicked']}"
        # 关键：timeout 只给了 10 秒，等人等了 30 秒。没把等待时间扣掉的话，
        # 循环早就在 10 秒处退出了，正文只会停在 FIRST。
        assert len(text) > len(FIRST) + 20, (
            f"答案回来之后没有接着读正文（只有 {len(text)} 字）——"
            f"多半是等用户的时间没从 timeout 里扣掉")
        assert sess.last_stats.get("answer") == 1, sess.last_stats
        print(f"  题面：{state['question']}  选项：{state['options']}")
        print(f"  点了第 {state['clicked'][0] + 1} 个；最终 {len(text)} 字（问之前 {len(FIRST)} 字）")
        print("drivers/ask_selftest: 通过")
        return 0
    finally:
        cdp_mod.asyncio.sleep = real_sleep


sys.exit(asyncio.run(main()))
