"""验证 rollout 读取：定位文件 → 只读新增 → 拆出一轮的正文和结束标记。

不需要真的跑 codex：用临时目录造一份形状一样的 jsonl，边写边读，模拟
「边跑边追加」和「半行」这两种真实情况。

运行：python rollout_selftest.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import drivers.rollout as rollout  # noqa: E402

TID = "01a241e2-98d7-7170-bbaa-9152045e0e11"


def line(**kw) -> str:
    return json.dumps(kw, ensure_ascii=False) + "\n"


def ev_msg(**p) -> str:
    return line(type="event_msg", payload=dict(p))


def assistant(text: str) -> str:
    return line(type="response_item",
                payload={"type": "message", "role": "assistant",
                         "content": [{"type": "input_text", "text": text}]})


def user(text: str) -> str:
    return line(type="response_item",
                payload={"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": text}]})


def main() -> None:
    root = tempfile.mkdtemp()
    try:
        day = os.path.join(root, "2026", "12", "05")
        os.makedirs(day)
        path = os.path.join(day, f"rollout-2026-12-05T00-28-19-{TID}.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            f.write(line(type="session_meta", payload={"session_id": TID}))
            f.write(ev_msg(type="task_started", turn_id="t-old"))
            f.write(assistant("上一轮的旧回答，绝不能算进这一轮"))
            f.write(ev_msg(type="task_complete", turn_id="t-old",
                           last_agent_message="上一轮的旧回答，绝不能算进这一轮"))

        # 定位：按 thread id 找文件
        assert rollout.find(TID, root) == path
        assert rollout.find("no-such-thread", root) is None
        print("[1/6] 按 thread id 定位到 rollout 文件")

        # 记账 → 投递前的位置
        tail = rollout.Tail(TID, root)
        assert tail.mark() == path
        turn = rollout.Turn()
        assert tail.poll() == [], "刚记完账不该读到旧内容"
        print("[2/6] mark() 之后旧内容不会被算进这一轮")

        # 边跑边追加：先写半行，确保不会被当成完整事件
        with open(path, "a", encoding="utf-8") as f:
            f.write(ev_msg(type="task_started", turn_id="t-new") + user("手机发来的问题"))
            f.write(assistant('这是第一段回答').rstrip("\n"))   # 故意不带换行：模拟半行
        turn.feed(tail.poll())
        assert turn.started and not turn.done, turn.__dict__
        assert turn.text == "", "半行不该被解析出正文"
        print("[3/6] 半行 JSON 被跳过，等它写完整")

        # 补上换行 → 这一段才算落地
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n")
        turn.feed(tail.poll())
        assert turn.text == "这是第一段回答", turn.text
        print("[4/6] 补齐换行后读到第一段：", turn.text)

        # 调工具之后又写了一段：必须累积，不能覆盖
        with open(path, "a", encoding="utf-8") as f:
            f.write(assistant("调完工具之后的第二段"))
        turn.feed(tail.poll())
        assert "第一段" in turn.text and "第二段" in turn.text, turn.text
        assert not turn.done
        print("[5/6] 一轮里多段正文按顺序累积")

        # 结束：task_complete 的 last_agent_message 最权威，覆盖前面攒的
        with open(path, "a", encoding="utf-8") as f:
            f.write(ev_msg(type="task_complete", turn_id="t-new",
                           last_agent_message="最终答复：两段合起来的完整版"))
        turn.feed(tail.poll())
        assert turn.done and not turn.error
        assert turn.text == "最终答复：两段合起来的完整版", turn.text
        print("[6/6] task_complete 收工，采用最终答复：", turn.text)

        # 报错的那一轮：done + error，调用方据此判失败
        t2 = rollout.Turn()
        t2.feed([json.loads(ev_msg(type="task_complete", turn_id="t-err",
                                   last_agent_message=None,
                                   error={"message": "403 Forbidden: 余额不足"}))])
        assert t2.done and "余额不足" in t2.error, t2.__dict__
        print("    错误轮：done=True，error=", t2.error)

        # 文件被截断（用户清了会话）：位置要回退，不能卡死在旧 offset
        with open(path, "w", encoding="utf-8") as f:
            f.write(ev_msg(type="task_started", turn_id="t-new2"))
        turn2 = rollout.Turn()
        turn2.feed(tail.poll())
        assert turn2.started, "文件变短后应该从头读"
        print("    截断后能自动从头读")

        print("\nrollout 读取验证通过。")
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
