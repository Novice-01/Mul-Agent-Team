"""验证 Codex「一键接管」：一条下拉 + 一个按钮，后台把五件事一次做完。

要守住的是「不许猜」：
  * 没绑会话时选最近用过的那条，而不是随便挑一个；
  * 已经绑过就沿用它，别因为「最近一条变了」就悄悄换人；
  * id 过期（rollout 找不到）要当场拒绝，不能把配置改成一个不通的目标；
  * 老配置里残留的 codex: cdp 不能再被写进去，接管要能把它改回来。

不碰真 codex：造一个假可执行文件，`daemon version` 先失败、`daemon start`
写个标记文件之后才成功，这样「没在跑 → 拉起来」那条分支也能测到。
临时 CODEX_HOME + 临时配置 + 临时库，跑在 8097 端口。

运行：python3 codex_takeover_selftest.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

TOKEN = "codex-takeover-selftest-0123456789"
PORT = 8097
BASE = f"http://127.0.0.1:{PORT}"

HOME = ""      # main() 里填，case 里造 state_5.sqlite 要用
OLD = "01a20000-1111-7000-8000-aaaaaaaaaaaa"     # 绑过的那条
NEW = "01a29999-2222-7000-8000-bbbbbbbbbbbb"     # 更近的一条
GONE = "01a2dead-3333-7000-8000-cccccccccccc"    # 只有 id，没有文件

FAKE = '''#!/usr/bin/env python3
import json, os, sys

home = os.environ["CODEX_HOME"]
marker = os.path.join(home, "daemon.up")
args = sys.argv[1:]

if args[:3] == ["app-server", "daemon", "version"]:
    if not os.path.exists(marker):
        print("Error: failed to connect to app-server-control.sock", file=sys.stderr)
        sys.exit(1)
    print('{"cli":"fake","app":"fake"}')
    sys.exit(0)

if args[:3] == ["app-server", "daemon", "start"]:
    open(marker, "w").write("1")
    print("started")
    sys.exit(0)

if args[:1] == ["app-server"]:
    # 双向通道的最小实现：接管会真起一次并握手（codex_app_server.verify），
    # 回一个 initialize 的 result 就算通过；没有这个分支，接管必须当场失败。
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            m = json.loads(line)
        except Exception:
            continue
        if m.get("method") == "initialize":
            sys.stdout.write(json.dumps({"id": m.get("id"),
                                         "result": {"userAgent": "fake"}}) + "\\n")
            sys.stdout.flush()
    sys.exit(0)

print("unknown args: " + repr(args), file=sys.stderr)
sys.exit(2)
'''


def call(path: str, payload=None, method: str | None = None):
    data = None
    headers = {"x-token": TOKEN}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8")
            try:
                return r.status, json.loads(body)
            except json.JSONDecodeError:
                return r.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, body


def wait_ready(proc: subprocess.Popen, seconds: int = 30) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit("服务提前退出，检查上面的报错")
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.3)
    raise SystemExit("服务启动超时")


def rollout(home: str, tid: str, title: str, age: float = 0.0) -> str:
    """造一条会话文件；age 越大越旧（列表按 mtime 倒序）。"""
    day = os.path.join(home, "sessions", "2026", "12", "05")
    os.makedirs(day, exist_ok=True)
    path = os.path.join(day, f"rollout-2026-12-05T00-00-00-{tid}.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "session_meta",
                            "payload": {"session_id": tid, "cwd": "/tmp/demo"}},
                           ensure_ascii=False) + "\n")
        f.write(json.dumps({"type": "response_item",
                            "payload": {"type": "message", "role": "user",
                                        "content": [{"type": "input_text", "text": title}]}},
                           ensure_ascii=False) + "\n")
    now = time.time() - age
    os.utime(path, (now, now))
    return path


def read_cfg(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def case_auto_pick(cfg_path: str) -> None:
    """没绑会话 → 自动选最近一条，并真起一次 app-server 验证双向。"""
    code, d = call("/api/panel/codex/takeover", {})
    assert code == 200, (code, d)
    assert d["thread"] == NEW, d
    assert d["label"] == "最近的对话", d

    texts = " / ".join(s["text"] for s in d["steps"])
    assert "自动选了最近一条" in texts, texts
    assert "握手通过" in texts, texts                 # 接管是真起一次，不是看 --help
    assert "双向" in texts, texts

    cfg = read_cfg(cfg_path)
    assert cfg["session_mode"]["codex"] == "app-server", cfg["session_mode"]
    assert d.get("mode") == "app-server", d          # 回包要说清最终走哪条
    assert cfg["sessions"]["codex"]["id"] == NEW, cfg["sessions"]
    assert cfg["sessions"]["codex"]["label"] == "最近的对话", cfg["sessions"]

    # 概览那侧要立刻能看到「审批会到手机」，否则用户点完还得自己再确认一遍
    code, ov = call("/api/panel/overview")
    cq = ov["codex_queue"]
    assert cq["enabled"] and cq["thread"] == NEW, cq
    assert "直接送到手机" in cq["hint"], cq["hint"]
    print("[1/6] 没绑会话 → 自动选最近一条 + 真起一次 app-server 握手 + 写成双向")
    print("     " + texts)


def case_keep_bound(cfg_path: str) -> None:
    """已经绑过就沿用它——不能因为「最近一条变了」把用户悄悄换到别的对话。"""
    code, d = call("/api/panel/codex/takeover", {"thread": OLD, "label": "持气率预测"})
    assert code == 200, (code, d)
    assert d["thread"] == OLD, d
    cfg = read_cfg(cfg_path)
    assert cfg["sessions"]["codex"]["id"] == OLD, cfg["sessions"]

    # 再点一次、不带参数：应该仍然用已绑那条，而不是退回最近一条
    code, d = call("/api/panel/codex/takeover", {})
    assert code == 200 and d["thread"] == OLD, d

    code, t = call("/api/panel/codex/targets?limit=10")
    assert code == 200, (code, t)
    assert t["current"] == OLD, t
    assert [r["id"] for r in t["targets"]][0] == NEW, "列表应该最近在前"
    assert any(r["current"] for r in t["targets"]), t
    print("[2/6] 已绑会话被沿用；下拉把「当前」标出来，列表最近在前")


def case_gone(cfg_path: str) -> None:
    """id 过期必须当场拒绝，并且配置不能被改坏。"""
    before = read_cfg(cfg_path)["sessions"]["codex"]
    code, d = call("/api/panel/codex/takeover", {"thread": GONE})
    assert code == 400, (code, d)
    detail = d.get("detail") if isinstance(d, dict) else str(d)
    assert "找不到 rollout" in detail, detail
    after = read_cfg(cfg_path)["sessions"]["codex"]
    assert after == before, f"拒绝之后配置却被改了：{before} -> {after}"
    print("[3/6] id 过期 → 当场拒绝，配置原样不动")
    print("     " + str(detail)[:110])


def state_db(home: str, mapping: dict[str, str]) -> None:
    """造一个最小的 state_5.sqlite：桌面版给会话起的名字（threads.name）在这。
    rollout 里只能看到首句，两个名字对不上时用户会以为选错了会话。"""
    import sqlite3
    con = sqlite3.connect(os.path.join(home, "state_5.sqlite"))
    con.execute("create table threads (id text, name text, title text, cwd text)")
    for sid, name in mapping.items():
        con.execute("insert into threads values (?,?,?,?)", (sid, name, "首句", "/tmp/demo"))
    con.commit()
    con.close()


def case_name_first(cfg_path: str) -> None:
    """桌面版起过名字的会话：下拉/toast/回执都该用那个名字，而不是首句。"""
    state_db(HOME, {NEW: "持气率预测 (3)"})

    code, t = call("/api/panel/codex/targets?limit=10")
    assert code == 200, (code, t)
    row = next(r for r in t["targets"] if r["id"] == NEW)
    assert row["title"] == "持气率预测 (3)", row
    assert row["name"] == "持气率预测 (3)", row
    assert row["first"] == "最近的对话", row          # 首句还留着，方便认

    # 换到另一条时，旧名字不能继续挂着——那会报「已接管 A」而实际接的是 B
    cfg = read_cfg(cfg_path)
    cfg["sessions"]["codex"] = {"id": OLD, "label": "上一条的名字"}
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    call("/api/panel/reload", {}, "POST")

    code, d = call("/api/panel/codex/takeover", {"thread": NEW})
    assert code == 200, (code, d)
    assert d["label"] == "持气率预测 (3)", d
    assert read_cfg(cfg_path)["sessions"]["codex"]["label"] == "持气率预测 (3)"
    print("[6/6] 名字优先用桌面版侧栏的 name；换目标时旧名字不残留")


def case_broken_channel(cfg_path: str) -> None:
    """app-server 起不来时必须当场拒绝，不能静默写成「投递」。

    这是这一版改动的全部要点：一条答不了审批的通道不该被当成「接管成功」，
    否则用户要等到第一次被审批卡住，才发现手机上根本没有卡片。
    """
    before = read_cfg(cfg_path)
    cfg = dict(before)
    cfg["codex_cmd"] = ["/bin/false", "exec", "{prompt}"]     # 秒退，握手必然失败
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    code, _ = call("/api/panel/reload", {}, "POST")
    assert code == 200, code

    code, d = call("/api/panel/codex/takeover", {"thread": OLD})
    assert code == 400, (code, d)
    detail = d.get("detail") if isinstance(d, dict) else str(d)
    assert "起不了 app-server" in detail, detail
    after = read_cfg(cfg_path)
    assert after["session_mode"]["codex"] == before["session_mode"]["codex"], \
        f"拒绝之后通道被改了：{before['session_mode']} -> {after['session_mode']}"
    assert after["sessions"]["codex"] == before["sessions"]["codex"], \
        f"拒绝之后绑定被改了：{before['sessions']['codex']} -> {after['sessions']['codex']}"

    # 恢复，后面的 case 还要用
    cfg["codex_cmd"] = before["codex_cmd"]
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    call("/api/panel/reload", {}, "POST")
    print("[4/6] app-server 起不来 → 当场拒绝，配置原样不动")
    print("     " + str(detail)[:110])


def case_legacy_cdp(cfg_path: str) -> None:
    """老配置残留 codex: cdp：接口拒绝、概览照样按双向判、接管能改回来。"""
    cfg = read_cfg(cfg_path)
    cfg["session_mode"]["codex"] = "cdp"
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)

    # 典型路径是「面板上点保存」，所以先从接口写一次，必须被挡回去
    code, d = call("/api/panel/sessions", {"session_mode": {"codex": "cdp"}}, "POST")
    assert code == 400, (code, d)
    assert "CDP" in str(d.get("detail")), d

    # 文件里残留的值：codex 恒走 app-server，概览不能因为一个死值就显示「没启用」。
    # 直接改盘上的文件不会动到内存里的配置，先让服务重读一次——这也正是
    # 「有人手改 config.json」时的真实路径。
    code, _ = call("/api/panel/reload", {}, "POST")
    assert code == 200, code
    code, ov = call("/api/panel/overview")
    cq = ov["codex_queue"]
    assert cq["enabled"] and cq["mode"] == "app-server", cq

    # 一键接管把它改回来
    code, d = call("/api/panel/codex/takeover", {"thread": OLD})
    assert code == 200, (code, d)
    assert read_cfg(cfg_path)["session_mode"]["codex"] == "app-server"
    print("[5/6] codex 的 cdp 残留：接口拒绝、概览按双向判、一键接管改回 app-server")


def main() -> None:
    tmp = tempfile.mkdtemp()
    global HOME
    home = HOME = os.path.join(tmp, "codex_home")
    cfg_path = os.path.join(tmp, "config.json")
    try:
        rollout(home, OLD, "持气率预测", age=3600)
        rollout(home, NEW, "最近的对话", age=60)

        exe = os.path.join(tmp, "codex")
        with open(exe, "w", encoding="utf-8") as f:
            f.write(FAKE)
        os.chmod(exe, 0o755)

        cfg = {
            "token": TOKEN,
            "port": PORT,
            "workdir": tmp,
            "codex_cmd": [exe, "exec", "{prompt}"],
            "timeout": 20,
            "session_mode": {"codex": "duplex", "workbuddy": "cooperative",
                             "antigravity": "cooperative"},
            "sessions": {},
            "scheduler": {"enabled": False},
        }
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

        env = dict(os.environ)
        env["CHATROOM_CONFIG"] = cfg_path
        env["CHATROOM_DB"] = os.path.join(tmp, "room.db")
        env["CODEX_HOME"] = home                 # 让 codex_sessions / rollout 认这个目录

        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
             "--port", str(PORT), "--log-level", "warning"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            wait_ready(proc)
            case_auto_pick(cfg_path)
            case_keep_bound(cfg_path)
            case_gone(cfg_path)
            case_broken_channel(cfg_path)
            case_legacy_cdp(cfg_path)
            case_name_first(cfg_path)
            print("\n一键接管验证通过。")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
