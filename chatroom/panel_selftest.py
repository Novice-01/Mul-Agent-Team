"""桌面面板自测：权限隔离、配置读写、会话绑定、任务操作。

起一个临时服务（独立端口 + 临时库），不碰真实配置和数据。运行：
    python panel_selftest.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

TOKEN = "panel-selftest-token-0123456789"
PORT = 8098
BASE = f"http://127.0.0.1:{PORT}"


def call(path: str, payload=None, token: str = TOKEN, method: str | None = None):
    data = None
    headers = {}
    if token:
        headers["x-token"] = token
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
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


def wait_ready(proc: subprocess.Popen, seconds: int = 25) -> None:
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


def check_guard() -> None:
    """非本机来源必须被挡掉——这条是面板的安全底线。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import panel_api
    from fastapi import HTTPException

    class Client:
        host = "100.64.0.7"

    class Req:
        client = Client()
        query_params: dict = {}
        headers: dict = {}

    panel_api.configure(auth=lambda request: None)
    try:
        panel_api.guard(Req())
    except HTTPException as exc:
        assert exc.status_code == 403, exc.status_code
        return
    raise AssertionError("公网来源竟然通过了守卫")


def main() -> None:
    tmp = tempfile.mkdtemp()
    cfg = {
        "token": TOKEN,
        "port": PORT,
        "workdir": tmp,
        "codex_cmd": ["codex-not-installed", "exec", "{prompt}"],
        "timeout": 20,
        "session_mode": {"codex": "duplex", "workbuddy": "cooperative", "antigravity": "cooperative"},
        "require_approval": True,
        "scheduler": {"enabled": False, "tick": 10, "nudge_after": 180,
                      "reassign_after": 900, "offline_after": 300, "fallback": "codex"},
        "sessions": {},
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)

    env = dict(os.environ)
    env["CHATROOM_CONFIG"] = cfg_path
    env["CHATROOM_DB"] = os.path.join(tmp, "room.db")

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        wait_ready(proc)
        print("[1/9] 服务起来了")

        code, html = call("/panel")
        assert code == 200 and "控制台" in html, (code, str(html)[:80])
        print("[2/9] /panel 返回控制台页面")

        code, ov = call("/api/panel/overview")
        assert code == 200, ov
        assert ov["server"]["port"] == PORT
        assert len(ov["agents"]) == 3
        assert ov["sessions"]["codex"] == "app-server"
        assert ov["config"]["token"] == TOKEN
        print(f"[3/9] 概览：{len(ov['agents'])} 个成员，"
              f"{ov['stats']['messages']} 条消息，数据库 {ov['server']['db_human']}")

        code, _ = call("/api/panel/overview", token="")
        assert code == 401, code
        code, _ = call("/api/panel/overview", token="wrong")
        assert code == 401, code
        print("[4/9] 没带 token / token 不对 → 401")

        check_guard()
        print("[5/9] 非本机来源 → 403（公网隧道进不来）")

        # 坏 JSON 必须被拒，而且不能把配置文件写坏
        code, err = call("/api/panel/config", {"json": "{ not json"})
        assert code == 400, (code, err)
        with open(cfg_path, encoding="utf-8") as f:
            assert json.load(f)["timeout"] == 20, "坏 JSON 竟然改了文件"

        # 坏字段也要拦
        bad = dict(cfg, port=99999)
        code, err = call("/api/panel/config", {"json": bad})
        assert code == 400, (code, err)

        good = dict(cfg, timeout=123)
        code, res = call("/api/panel/config", {"json": good})
        assert code == 200 and res["ok"], res
        with open(cfg_path, encoding="utf-8") as f:
            assert json.load(f)["timeout"] == 123
        assert res["backup"] and os.path.exists(res["backup"]), res
        print("[6/9] 配置：坏 JSON / 坏字段被拒，好配置落盘并留了备份")

        # 会话绑定写进去，状态表也要跟着变
        code, res = call("/api/panel/sessions", {
            "session_mode": {"codex": "duplex", "antigravity": "cdp"},
            "sessions": {"codex": {"id": "th_abc", "label": "重构 data 管线"}},
        })
        assert code == 200, res
        with open(cfg_path, encoding="utf-8") as f:
            saved = json.load(f)
        assert saved["sessions"]["codex"]["id"] == "th_abc"
        assert saved["session_mode"]["antigravity"] == "cdp"
        code, ov = call("/api/panel/overview")
        codex = next(a for a in ov["agents"] if a["id"] == "codex")
        assert codex["session_label"] == "重构 data 管线", codex
        print("[7/9] 会话绑定已保存，成员面板显示「会话：重构 data 管线」")

        # 一键接管只写 drivers，从来不写 sessions；以前概览这时只能显示
        # 「CDP 通道已接管」，看着像根本没绑上。现在按通道的事实自己补一条
        # 显示名——补的是状态表，不是配置文件。
        # Antigravity 已经不走 cdp 了（要杀掉重开，接管改成本地接口），所以这里
        # 用 hub 验：配置里没名字时，概览也得给出「Antigravity · 本地接口」。
        with open(cfg_path, encoding="utf-8") as f:
            raw = json.load(f)
        raw.setdefault("drivers", {}).setdefault("antigravity", {})["cdp_url"] = "http://127.0.0.1:9333"
        raw["session_mode"]["antigravity"] = "hub"
        raw.setdefault("sessions", {})["antigravity"] = {"id": "agy-1"}
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False)
        code, res = call("/api/panel/reload", {})
        assert code == 200, res
        code, ov = call("/api/panel/overview")
        ag = next(a for a in ov["agents"] if a["id"] == "antigravity")
        assert ag["session_label"] == "Antigravity · 本地接口", ag

        # 任务：造一条排队任务，面板取消它
        code, sent = call("/api/send", {"content": "/w 读一下数据目录"})
        assert code == 200 and sent["tasks"], sent
        tid = sent["tasks"][0]["id"]
        code, res = call(f"/api/panel/tasks/{tid}/action", {"action": "cancel"})
        assert code == 200 and res["status"] == "canceled", res
        code, tl = call("/api/panel/tasks?limit=20")
        row = next(t for t in tl["tasks"] if t["id"] == tid)
        assert row["status"] == "canceled", row

        # 危险指令被拦 → 面板直接批准
        code, blocked = call("/api/send", {"content": "/c rm -rf /tmp/xxx"})
        assert "blocked" in blocked, blocked
        bid = blocked["blocked"]
        code, res = call(f"/api/panel/tasks/{bid}/action", {"action": "approve"})
        assert code == 200 and res["status"] == "queued", res
        print("[8/9] 任务：取消生效，被拦截的指令从面板批准后重新入队")

        # 换口令：必须立刻生效，否则"改了 token 以为安全了"是最危险的一种假象
        with open(cfg_path, encoding="utf-8") as f:
            rotated = json.load(f)
        rotated["token"] = "rotated-token-abcdefghijkl"
        code, res = call("/api/panel/config", {"json": rotated})
        assert code == 200 and res["token_changed"], res
        code, _ = call("/api/panel/overview")                      # 旧口令
        assert code == 401, code
        code, _ = call("/api/panel/overview", token=rotated["token"])   # 新口令
        assert code == 200, code
        print("[9/9] 换口令：旧口令立即 401，新口令直接可用（无需重启）")

        code, doc = call("/api/panel/doctor", {}, token=rotated["token"])
        assert code == 200 and doc["results"], doc
        assert any(r["name"].startswith("端口") for r in doc["results"]), doc["results"]
        # 计数必须和结果对得上：之前按 "x" 数 BAD（实际是 "✗"），
        # 有 ✗ 也报「必须修 0 项」，自检等于在骗人
        real_bad = sum(1 for r in doc["results"] if r["level"] == "✗")
        assert doc["bad"] == real_bad, f"bad 计数不对：报 {doc['bad']}，实际 {real_bad}"
        assert doc["ok"] == (real_bad == 0), doc
        names = [r["name"] for r in doc["results"]]
        print("\n自检项：", "、".join(names))
        print(f"  必须修 {doc['bad']} 项，建议 {doc['warn']} 项")
        print("全部通过。")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
