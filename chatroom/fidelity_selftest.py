"""保真度自测：结构块 → markdown、老库迁移、落库格式、渲染器安全性。

    python fidelity_selftest.py

渲染器那部分要 node，没有就跳过——它是唯一一段非 Python 的客户端代码，
单独测不了就只能靠人工看，所以宁可在这里显式 skip 并说清楚。
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).parent


def test_blocks() -> None:
    from md_extract import blocks_to_markdown as md

    # 代码块：围栏里出现 ``` 时围栏要加长，否则提前闭合、后面全乱
    out = md([{"k": "code", "lang": "js", "v": "a = `x`;\nif (a) {\n  b();\n}"}])
    assert out.startswith("```js\n"), out
    assert out.endswith("\n```"), out
    assert "  b();" in out, f"缩进丢了：{out!r}"

    out = md([{"k": "code", "lang": "", "v": "含 ``` 的正文"}])
    assert out.startswith("````"), f"围栏没有加长：{out!r}"
    assert out.endswith("````"), out

    # 表格：没有表头也要能成表（markdown 必须有分隔行）
    out = md([{"k": "table", "head": 0, "rows": [["a", "b"], ["1", "2"]]}])
    lines = out.splitlines()
    assert lines[0] == "| a | b |", out
    assert lines[1] == "| --- | --- |", out
    assert lines[2] == "| 1 | 2 |", out

    # 单元格里的竖线必须转义，否则整行错位
    out = md([{"k": "table", "rows": [["a\\|b", "c"]]}])
    assert "a\\|b" in out, out

    # 嵌套列表：靠缩进，且连续项之间不能有空行（否则变松散列表）
    out = md([
        {"k": "li", "o": 0, "n": 1, "d": 0, "p": [{"v": "一"}]},
        {"k": "li", "o": 0, "n": 1, "d": 1, "p": [{"v": "一之一"}]},
        {"k": "li", "o": 0, "n": 1, "d": 0, "p": [{"v": "二"}]},
    ])
    assert out == "- 一\n  - 一之一\n- 二", repr(out)

    # 有序列表保持编号
    out = md([{"k": "li", "o": 1, "n": 3, "d": 0, "p": [{"v": "第三"}]}])
    assert out == "3. 第三", repr(out)

    # 引用
    out = md([{"k": "p", "q": 1, "p": [{"v": "注意"}]}])
    assert out == "> 注意", repr(out)

    # 危险协议在**数据层**就得拦掉：内容要落库、可能被别的地方读走
    out = md([{"k": "p", "p": [{"v": "点我", "href": "javascript:alert(1)"}]}])
    assert "javascript" not in out, out
    assert out == "点我", repr(out)

    out = md([{"k": "p", "p": [{"v": "看", "href": "https://e.com/x"}]}])
    assert out == "[看](https://e.com/x)", repr(out)

    # 相邻同属性的片段要合并：`**粗****的**` 这种四个星号连在一起会被切错
    out = md([{"k": "p", "p": [{"v": "粗", "b": 1}, {"v": "的", "b": 1}]}])
    assert out == "**粗的**", repr(out)

    # 属性不同就不能并，否则会把没加粗的字也加粗
    out = md([{"k": "p", "p": [{"v": "粗", "b": 1}, {"v": "细"}]}])
    assert out == "**粗**细", repr(out)

    # 空块不能产出空段落
    assert md([]) == ""
    assert md([{"k": "p", "p": []}]) == ""
    assert md([{"k": "code", "v": "   "}]) == ""
    print("  ok  blocks_to_markdown：围栏/表格/列表/引用/链接白名单")


def test_migration() -> None:
    d = tempfile.mkdtemp(prefix="agentroom-fid-")
    path = pathlib.Path(d) / "db.sqlite"
    # 造一个「老库」：messages 表没有 fmt 列，且有历史数据
    c = sqlite3.connect(path)
    c.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,"
        " sender TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL,"
        " task_id TEXT, meta TEXT)"
    )
    c.execute("INSERT INTO messages(ts,sender,kind,content) VALUES(1,'codex','agent','旧消息')")
    c.commit()
    c.close()

    os.environ["CHATROOM_DB"] = str(path)
    import db as dbm
    import importlib
    importlib.reload(dbm)
    dbm.init()
    dbm.init()   # 幂等：第二次不能再报 duplicate column

    cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(messages)")}
    assert "fmt" in cols, cols
    rows = dbm.recent_messages(10)
    assert rows and rows[0]["fmt"] == "plain", rows
    print("  ok  老库补 fmt 列，历史消息回落到 plain（重复 init 不报错）")


def test_roundtrip() -> None:
    d = tempfile.mkdtemp(prefix="agentroom-fid2-")
    os.environ["CHATROOM_DB"] = str(pathlib.Path(d) / "db.sqlite")
    import db as dbm
    import importlib
    importlib.reload(dbm)
    dbm.init()

    m = dbm.add_message("codex", "agent", "```py\nx=1\n```", fmt="markdown")
    assert m["fmt"] == "markdown", m

    dbm.set_message_content(m["id"], "# 标题\n\n正文", "markdown",
                            meta={"stream": False, "steps": [
                                {"type": "command", "title": "$ ls", "detail": "a.py",
                                 "exit_code": 0}]})
    got = dbm.recent_messages(5)[0]
    assert got["fmt"] == "markdown", got
    meta = json.loads(got["meta"])
    assert meta["steps"][0]["title"] == "$ ls", meta
    assert meta["stream"] is False, meta
    print("  ok  落库带 fmt 与 steps，读回来一字不差")


def test_renderer() -> None:
    node = shutil.which("node")
    if not node:
        print("  skip 渲染器自测（没装 node）")
        return
    r = subprocess.run([node, str(HERE / "client" / "md_test.js")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
    print("  ok  " + (r.stdout.strip() or "渲染器自测通过"))


def main() -> None:
    test_blocks()
    test_migration()
    test_roundtrip()
    test_renderer()
    print("保真度自测全部通过")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
