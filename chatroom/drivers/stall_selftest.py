"""回归：正文停长不等于说完了。

模型调工具、或者写完一段转去思考时，正文会静默十几秒到几分钟。如果收工
条件只看「正文连续 settle 秒没变长」，这时候就会把半截话当成完整答复落库
（2.6.20 及以前的行为，12-04 00:23 那条只剩 39 字）。

直接跑：
    python3 drivers/stall_selftest.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import drivers.cdp as cdp_mod                        # noqa: E402
from drivers.cdp import CDPDriver                    # noqa: E402

FIRST = "手机端发出的消息已经发送成功，" * 3          # ~45 字
REST = "这是后面那一大段姗姗来迟的解释，本来会被丢掉。" * 8

# 假页面时间线（秒，从发出消息算起）
GROW_UNTIL = 3.0      # 0~3s：正文长到 FIRST
STALL_UNTIL = 43.0    # 3~43s：正文不动，但页面还在生成（调工具）
DONE_AT = 50.0        # 43~50s：补完全文，之后生成结束


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0


async def run(busy_sel: str) -> int:
    """跑一遍真实的 _ask()，返回最终收到的字数。"""
    clock = Clock()
    cdp_mod.time.time = lambda: clock.t
    real_sleep = asyncio.sleep

    async def fake_sleep(d):
        clock.t += d

    cdp_mod.asyncio.sleep = fake_sleep
    try:
        sess = CDPDriver({
            "input": "#in", "send": "#send", "reply": "#reply",
            "poll": 0.4, "settle": 1.5, "timeout": 180,
            "busy": busy_sel, "structured": False,
        })
        sess.ws = object()                 # 跳过 connect()
        t0 = clock.t

        async def fake_eval(js):
            el = clock.t - t0
            if el < GROW_UNTIL:
                return FIRST[: int(len(FIRST) * el / GROW_UNTIL)]
            if el < STALL_UNTIL:
                return FIRST                       # 停长：模型在调工具
            if el < DONE_AT:
                k = (el - STALL_UNTIL) / (DONE_AT - STALL_UNTIL)
                return FIRST + REST[: int(len(REST) * k)]
            return FIRST + REST

        async def noop(*a, **k):
            return None

        async def sent(*a, **k):
            return True

        async def still_generating():
            return (clock.t - t0) < DONE_AT

        async def always_idle():
            return False

        sess.eval = fake_eval
        sess._wait_idle = noop
        sess._send_once = sent
        sess.read_markdown = noop
        # 没配 busy 选择器时真实实现里 _busy() 恒为 False —— 旧行为等价于
        # 「只看正文停不停长」，那一轮必须照实给 False。
        sess._busy = still_generating if busy_sel else always_idle

        text = await sess._ask("测试")
        return len(text or "")
    finally:
        cdp_mod.asyncio.sleep = real_sleep


async def main() -> int:
    full = len(FIRST) + len(REST)

    old = await run("")
    assert old < len(FIRST) + 5, (
        f"旧口径应当截断在首段附近（实际 {old} 字）——"
        f"如果这条挂了，说明测试前提变了：正文不再停长，或 settle 变小了")
    print(f"  旧口径（只看正文停长）: {old} 字 → 截断")

    new = await run(".cr-send-button--stop")
    assert new >= full - 5, f"新口径应当等到全文 {full} 字，实际只有 {new} 字"
    print(f"  新口径（还在生成就继续等）: {new} 字 → 完整")
    print("drivers/stall_selftest: 通过")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
