"""把一条自然语言指令分派给本机 agent：Codex 直接执行，WorkBuddy 走信箱。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid


def _resolve(exe: str) -> list:
    """Windows 上 codex 通常是 .cmd，CreateProcess 不能直接跑，需要过一层 cmd /c。"""
    path = shutil.which(exe)
    if not path:
        return [exe]
    if path.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", path]
    return [path]


def run_codex(prompt: str, cfg: dict) -> str:
    tpl = cfg.get("codex_cmd") or ["codex", "exec", "{prompt}"]
    cmd = _resolve(tpl[0]) + [a.replace("{prompt}", prompt) for a in tpl[1:]]
    timeout = int(cfg.get("timeout", 900))
    try:
        proc = subprocess.run(
            cmd,
            cwd=cfg["workdir"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"[超时] Codex 超过 {timeout}s 未结束，已放弃等待。"
    except FileNotFoundError:
        return "[未找到] 配置里的 codex 命令不可执行，请检查 codex_cmd 或 PATH。"

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        body = out or err[-1500:]
        return f"[codex 退出码 {proc.returncode}]\n{body}"
    return out or err or "(无输出)"


def send_to_workbuddy(prompt: str, cfg: dict) -> str:
    """投递到信箱，由 WorkBuddy 的定时自动化领取。返回任务 id。"""
    inbox = cfg["inbox_dir"]
    os.makedirs(inbox, exist_ok=True)
    tid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    path = os.path.join(inbox, f"{tid}.json")
    payload = {
        "id": tid,
        "ts": time.time(),
        "prompt": prompt,
        "status": "pending",
        "from": "wecom",
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return tid


def read_outbox(cfg: dict, limit: int = 5) -> str:
    outbox = cfg["outbox_dir"]
    if not os.path.isdir(outbox):
        return "(还没有结果)"
    files = sorted(
        (f for f in os.listdir(outbox) if f.endswith(".json")),
        reverse=True,
    )[:limit]
    if not files:
        return "(还没有结果)"
    lines = []
    for name in files:
        try:
            with open(os.path.join(outbox, name), encoding="utf-8") as f:
                d = json.load(f)
            lines.append(f"· {d.get('id', name)}：{str(d.get('result', ''))[:400]}")
        except Exception as exc:
            lines.append(f"· {name}：读取失败 {exc}")
    return "\n".join(lines)
