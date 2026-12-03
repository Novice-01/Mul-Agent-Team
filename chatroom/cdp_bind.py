#!/usr/bin/env python3
"""把某个成员的通道切到 CDP —— 不区分具体应用，WorkBuddy / Antigravity 共用一套。

协作式（等它自己来调 room_pull）做不到秒级：工具没人调用就不动，任务只能躺到
15 分钟被改派。CDP 是服务端像人一样往界面里打字、点发送、读回复区。

难点是 `--remote-debugging-port` 是 Electron/CDP 的**启动参数**，应用跑起来之后
补不了，必须退掉重开。这个模块把那一整套动作包成函数：

    quit_app() → launch_with_debug_port() → wait_port() → wait_for_panel()
    → suggest() → write_config() → reload_running()

面板那边一个按钮就是按这个顺序调一遍。命令行入口见 cdp_takeover.py。
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from drivers.cdp import CDPDriver, list_targets  # noqa: E402
from drivers.probe import COLLECT_JS, suggest  # noqa: E402
from drivers.profiles import merge_driver, sanitize_draft  # noqa: E402

CFG_PATH = os.path.join(HERE, "config.json")

# 每个成员的启动信息。注意不能靠进程名认人：WorkBuddy 的主进程其实叫
# "Electron"，辅助进程和它同名；Antigravity 有 "Antigravity Helper"。
# 所以统一按「可执行文件所在目录」这个路径前缀来认主进程。
AGENTS: dict = {
    "workbuddy": {
        "name": "WorkBuddy",
        "app": "/Applications/WorkBuddy.app",
        "port": 9223,
        "app_key": "workbuddy_app",
    },
    "antigravity": {
        "name": "Antigravity",
        "app": "/Applications/Antigravity.app",
        "port": 9222,
        "app_key": "antigravity_app",
    },
    # Codex 是命令行/桌面 IDE 里的对话，不是独立的 .app：没有可退出的主进程，
    # 也不能靠 open -a 带调试端口重启。只走「只重新探测」这条路径——用户自己
    # 带 --remote-debugging-port 启动 Codex 的界面，面板连上后探选择器写配置。
    "codex": {
        "name": "Codex",
        "app": "",
        "port": 9224,
        "app_key": "codex_app",
        "launchable": False,
    },
}


# ------------------------------------------------------------------ 进程与端口

def spec(agent: str) -> dict:
    if agent not in AGENTS:
        raise KeyError(f"不认识的成员：{agent}")
    return AGENTS[agent]


def resolve_app(agent: str, cfg: dict | None = None) -> str:
    """应用路径：配置里写死的优先，其次 /Applications 与 ~/Applications。"""
    s = spec(agent)
    override = (cfg or {}).get(s["app_key"])
    if override:
        return str(override)
    for base in ("/Applications", os.path.expanduser("~/Applications")):
        p = os.path.join(base, os.path.basename(s["app"]))
        if os.path.exists(p):
            return p
    return s["app"]


def _prefixes(agent: str) -> list[str]:
    """候选主进程路径前缀。config 指的应用位置和实际跑的位置可能不同。"""
    name = os.path.basename(spec(agent)["app"])
    cands = [resolve_app(agent)]
    cands += [os.path.join(b, name) for b in ("/Applications", os.path.expanduser("~/Applications"))]
    out = []
    for app in cands:
        pre = os.path.join(app, "Contents", "MacOS") + "/"
        if pre not in out:
            out.append(pre)
    return out


def _proc(agent: str) -> tuple[int | None, str, list[str]]:
    """找到主进程，返回 (pid, exe 名, 启动参数)。

    用 `pgrep -fl` 而不是 `ps`：受限环境里 ps 看不了别人的进程，
    pgrep 可以。输出格式是「pid 完整命令行」。
    """
    prefixes = _prefixes(agent)
    try:
        out = subprocess.run(["pgrep", "-fl", prefixes[0]],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return None, "", []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        pid_s, _, rest = line.partition(" ")
        if not pid_s.isdigit():
            continue
        for pre in prefixes:
            if not rest.startswith(pre):
                continue
            tail = rest[len(pre):]
            exe = tail.split(" ")[0] if tail else ""
            if not exe or "/" in exe:      # 嵌套的辅助进程，不是主进程
                continue
            return int(pid_s), exe, tail[len(exe):].split()
    return None, "", []


def main_pid(agent: str) -> int | None:
    return _proc(agent)[0]


def alive(agent: str) -> bool:
    return main_pid(agent) is not None


def port_open(port: int, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def launch_args(agent: str) -> list[str]:
    """把主进程当前的启动参数捞出来（去掉调试相关的）。

    为什么要捞：Antigravity 是带 `--proxy-server=...` 启动的，直接
    `open -a ... --args --remote-debugging-port` 会把代理参数丢掉，
    重开之后它就上不了网了。
    """
    drop = ("--remote-debugging-port", "--remote-allow-origins",
            "--no-sandbox", "--user-data-dir")
    args = _proc(agent)[2]
    # 只留 -- 开头的：命令行按空格重新切过，值里带空格的半截 token 拼不回去，
    # 宁可丢掉也不要传错。
    return [a for a in args if a.startswith("--") and not a.startswith(drop)]


def quit_app(agent: str, note=None, wait: float = 20.0) -> None:
    """正常退出（走 NSApplication，能存住窗口状态），退不掉再按路径强杀。"""
    s = spec(agent)
    if not alive(agent):
        return
    if note:
        note("quitting", f"正在退出 {s['name']}…（正在跑的那个会话会断）")
    app_name = os.path.basename(s["app"])[: -len(".app")]
    subprocess.run(["osascript", "-e", f'quit app "{app_name}"'],
                   capture_output=True, timeout=20)
    end = time.time() + wait
    while time.time() < end:
        if not alive(agent):
            return
        time.sleep(1)
    if note:
        note("quitting", "没退干净，强制结束")
    e = _proc(agent)[1]
    if e:
        subprocess.run(["pkill", "-f", f"{_prefixes(agent)[0]}{e}"],
                       capture_output=True, timeout=10)
    time.sleep(3)


def launch_with_debug_port(agent: str, port: int, app: str | None = None,
                           note=None) -> None:
    app = app or resolve_app(agent)
    if not os.path.exists(app):
        raise RuntimeError(f"没找到 {app}；在 config.json 里把 {spec(agent)['app_key']} 指过去")
    keep = launch_args(agent)
    if note:
        note("launching", f"带调试端口 {port} 启动…" + (f"（沿用 {len(keep)} 个启动参数）" if keep else ""))
    subprocess.run(["open", "-a", app, "--args", *keep,
                    f"--remote-debugging-port={port}", "--remote-allow-origins=*"],
                   capture_output=True, timeout=30)


def wait_port(port: int, note=None, timeout: float = 45.0) -> None:
    if note:
        note("waiting", "等调试端口就绪…")
    end = time.time() + timeout
    while time.time() < end:
        if port_open(port):
            return
        time.sleep(1)
    raise RuntimeError(f"端口 {port} 一直没开。这个版本可能屏蔽了调试参数，"
                       f"或者应用启动就崩了。")


# ------------------------------------------------------------------ 页面探测

def _pick_page(entries: list) -> tuple[dict | None, dict | None]:
    """挑「真有对话输入框」的那个页面。

    不能按标题匹配：WorkBuddy 是 buddy-app:// 自定义 scheme、标题常为空，
    Antigravity 的标题还会随当前文件变。看哪个页面有可输入框最靠谱。

    entries 是 [(target, info)]——target 是 dict 不可哈希，不能当键。
    """
    best_t, best_i = None, None
    for t, info in entries:
        if not info or not info.get("inputs"):
            continue
        if best_i is None or len(info["inputs"]) >= len(best_i["inputs"]):
            best_t, best_i = t, info
    return best_t, best_i


async def scan_once(cdp_url: str) -> tuple[dict | None, dict | None]:
    targets = list_targets(cdp_url)
    pages = [t for t in targets if t.get("type") == "page"]
    entries: list = []
    for t in pages:
        d = CDPDriver({"cdp_url": cdp_url, "match": t.get("url", "")})
        try:
            await d.connect()
            info = await d.eval(COLLECT_JS) or {}
        except Exception:
            continue
        finally:
            await d.close()
        entries.append((t, info))
    best_t, best_i = _pick_page(entries)
    if best_t is None:
        titles = [f"{t.get('title') or '(无标题)'} {t.get('url', '')[:60]}" for t in pages]
        return None, {"pages": titles}
    return best_t, best_i


async def wait_for_panel(cdp_url: str, timeout: float, name: str = "应用",
                         on_tick=None) -> tuple[dict | None, dict | None]:
    end = time.time() + timeout
    last_note = 0.0
    info = None
    while time.time() < end:
        try:
            t, info = await scan_once(cdp_url)
        except Exception:
            t, info = None, None
        if t is not None:
            return t, info
        now = time.time()
        if now - last_note > 10:
            last_note = now
            if on_tick:
                msg = f"请在 {name} 里点开一个对话，会自动继续…"
                if info and info.get("pages"):
                    msg = f"看到 {len(info['pages'])} 个页面但都没有对话框，请在 {name} 里点开一个对话…"
                on_tick("waiting", msg)
        await asyncio.sleep(4)
    return None, info


# ------------------------------------------------------------------ 写配置

def write_config(draft: dict, path: str | None = None, agent: str = "workbuddy") -> str:
    """把 drivers.<agent> 和 session_mode.<agent> 写进去，返回 token（重载要用）。

    path 由调用方指定：面板用的是服务进程自己的 cfg_path，可能和这里的默认值不同。
    """
    cfg_path = path or CFG_PATH
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)

    drivers = dict(cfg.get("drivers") or {})
    cur = dict(drivers.get(agent) or {})
    # 探测拿不准时会退回整页容器或空值，这类值绝不能覆盖能用的选择器：
    # reply 变成整页、user_msg 变空 = 整页差分 = 问 A 答 B。
    draft, dropped = sanitize_draft(draft)
    if dropped:
        print(f"  [takeover] 丢掉不可用的探测值：{'、'.join(dropped)}")
    # 只补空位：cur.update(draft) 会把探测自带的 timeout=300 和猜歪的
    # reply（div.conversation-show-more-row）一起盖上去，正好把调好的配置打回原形。
    cur, kept = merge_driver(cur, draft)
    if kept:
        print(f"  [takeover] 保留原值，不覆盖：{'、'.join(kept)}")
    drivers[agent] = cur
    cfg["drivers"] = drivers

    modes = dict(cfg.get("session_mode") or {})
    modes[agent] = "cdp"
    cfg["session_mode"] = modes

    tmp = cfg_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, cfg_path)
    return cfg.get("token") or ""


def reload_running(cfg_token: str, port: int) -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/panel/reload",
        method="POST", data=b"{}",
        headers={"x-token": cfg_token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            return "服务已热重载" if r.status == 200 else f"重载返回 {r.status}"
    except Exception as exc:
        return f"重载失败（{exc}），重启服务后生效"


def _check_js(draft: dict) -> str:
    """问页面一句：这三个选择器现在能不能命中。"""
    pairs = {k: draft.get(k) for k in ("input", "send", "reply") if draft.get(k) and draft.get(k) != "body"}
    body = ",".join(f"{json.dumps(k)}: !!document.querySelector({json.dumps(v)})"
                    for k, v in pairs.items())
    return f"(()=>({{{body}}}))()"


async def _verify(cdp_url: str, page_url: str, draft: dict) -> dict:
    """写进配置之前先验一遍。

    探测出来的东西不一定真能用：页面可能刚切过视图、选择器可能只在那张
    卡片上存在。这里挨个试，命不中的降级处理，别把坏配置写下去让人
    事后对着「找不到输入框」猜。
    """
    d = CDPDriver({"cdp_url": cdp_url, "match": page_url})
    try:
        await d.connect()
        res = await d.eval(_check_js(draft)) or {}
    finally:
        await d.close()
    return res


def draft_from(info: dict, cdp_url: str) -> dict:
    """suggest() 的结果 + 本应用必须覆盖的字段。"""
    draft = suggest(info or {})
    draft["cdp_url"] = cdp_url.rstrip("/")
    # match 只在同端口有多个页面时用来挑目标；这类应用的页面标题会变，
    # 留空反而更稳（picker 自己会挑有输入框的那个）。
    draft["match"] = ""
    draft["timeout"] = 300
    # 接管的意思就是「锁当前这个窗口」，之前留下的标题锁必须清掉：
    # 换了对话之后旧标题对不上，每次发送都会被自己拦下来。
    draft["expect_title"] = ""
    draft["title"] = ""
    return draft


async def takeover(agent: str, port: int | None = None, restart: bool = True,
                   wait: float = 180.0, cfg_path: str | None = None,
                   server_port: int | None = None, note=None) -> dict:
    """完整流程。note(state, detail) 用来往面板推进度。"""
    s = spec(agent)
    port = int(port or s["port"])
    if not s.get("launchable", True):
        # Codex 这类没有独立主进程的成员：不退出、不重启，只连已经开着的调试端口。
        # 强行走 quit_app/launch 会拿空路径去 pgrep，得到一堆误杀。
        if restart:
            restart = False
        if not port_open(port):
            raise RuntimeError(
                f"端口 {port} 没开。Codex 不能由面板代劳重启："
                f"请自己带 --remote-debugging-port={port} 打开 Codex 的对话界面，"
                f"再点「只重新探测」。")
    elif restart:
        quit_app(agent, note)
        if alive(agent):
            raise RuntimeError(f"{s['name']} 没退掉，可能是它自己弹了确认框")
        launch_with_debug_port(agent, port, note=note)
    elif not port_open(port):
        raise RuntimeError(f"端口 {port} 没开——{s['name']} 不是带调试端口启动的，先点「一键接管」。")

    wait_port(port, note)
    if note:
        note("waiting", f"请在 {s['name']} 里点开一个对话，会自动继续…")
    target, info = await wait_for_panel(f"http://127.0.0.1:{port}", wait, s["name"], note)
    if target is None:
        raise RuntimeError(f"等太久仍没找到 {s['name']} 的对话输入框。点开一个对话后再点「只重新探测」。")

    draft = draft_from(info, f"http://127.0.0.1:{port}")
    url = f"http://127.0.0.1:{port}"
    if note:
        note("verifying", "核对探到的选择器…")
    ok = await _verify(url, target.get("url", ""), draft)
    if not ok.get("input"):
        raise RuntimeError(f"探到的输入框 {draft['input']} 在这一页上找不到，多半是页面刚切走了。"
                           f"确认对话是打开的，再点「只重新探测」。")
    degraded = []
    if draft.get("send") and not ok.get("send"):
        draft["send"] = ""      # 驱动会退化成按 Enter 发送
        degraded.append("没认出发送键，改用回车发送")
    if draft.get("reply") and draft["reply"] != "body" and not ok.get("reply"):
        draft["reply"] = "body"
        degraded.append("没认出消息区，回复区退回整页")

    had_lock = False
    try:
        with open(cfg_path or CFG_PATH, encoding="utf-8") as f:
            had_lock = bool(((json.load(f).get("drivers") or {}).get(agent) or {}).get("expect_title"))
    except Exception:
        pass
    # 这两步必须丢到线程里：reload 是往「自己这个进程」发 HTTP 请求，
    # 同步调用会把事件循环堵住，服务端答不了，请求自己超时。
    token = await asyncio.to_thread(write_config, draft, cfg_path, agent)
    msg = await asyncio.to_thread(reload_running, token, int(server_port or 8090))
    detail = (f"已切到 CDP（input={draft['input']}，send={draft['send'] or '回车'}）。{msg}")
    if had_lock:
        detail += " 之前的标题锁已清掉（接管即锁当前窗口）。"
    for d in degraded:
        detail += f" {d}。"
    if draft["reply"] == "body":
        detail += " 回复区是整页差分。"
    if note:
        note("done", detail)
    return {"draft": draft, "detail": detail, "page": target.get("title") or ""}
