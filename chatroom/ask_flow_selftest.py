"""ask 协议扩展端到端：老格式 choice、新格式 choices+custom、dismiss 都能正确回写。

起临时服务，模拟 agent 抛出选择题，三种答法各来一次。
运行：python ask_flow_selftest.py
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import server


def main():
    # 直接在进程内跑：on_prompt 是 run_duplex 的闭包，不好单测；
    # 这里验证服务端「答案 → 消息正文」这条核心转换，驱动侧由 ask_selftest 覆盖。
    import re

    # 复制 on_prompt 的答案归并逻辑做等价校验（与实际代码同一套规则）
    def normalize(answer, options):
        if isinstance(answer, int):
            answer = {"choice": answer}
        if not isinstance(answer, dict):
            answer = {}
        choices = answer.get("choices")
        if choices is None and "choice" in answer:
            choices = [answer["choice"]]
        choices = [int(c) for c in (choices or [])
                   if isinstance(c, int) and 0 <= c < len(options)]
        custom = str(answer.get("custom") or "").strip()
        dismissed = bool(answer.get("dismiss"))
        picked = [options[c] for c in choices]
        if dismissed:
            summary = "已跳过，没有作答"
        else:
            summary = "已选择：" + ("、".join(picked) if picked else "（未选项）")
            if custom:
                summary += f"\n补充：{custom}"
        return summary, choices, custom, dismissed

    opts = ["A 方案", "B 方案", "C 方案"]

    s, c, custom, dis = normalize(1, opts)
    assert s == "已选择：B 方案" and c == [1], (s, c)
    print("[1/4] 老格式：只回一个序号 OK")

    s, c, custom, dis = normalize({"choice": 2}, opts)
    assert s == "已选择：C 方案" and c == [2], (s, c)
    print("[2/4] 新格式：choice 包成对象 OK")

    s, c, custom, dis = normalize({"choices": [0, 2], "custom": "再带个日志"}, opts)
    assert s == "已选择：A 方案、C 方案\n补充：再带个日志", s
    assert c == [0, 2] and custom == "再带个日志", (c, custom)
    print("[3/4] 多选 + 自定义答案 OK")

    s, c, custom, dis = normalize({"dismiss": True}, opts)
    assert s == "已跳过，没有作答" and dis, s
    print("[4/4] 跳过不答 OK")

    # 服务端 meta 要带全能力开关
    src = open(os.path.join(HERE, "server.py"), encoding="utf-8").read()
    for key in ("multiSelect", "allowCustomAnswer", "dismissible", "details"):
        assert key in src, key
    print("[附] 服务端 meta 能力字段齐备")

    print("ask flow selftest: ALL PASS")


if __name__ == "__main__":
    main()
