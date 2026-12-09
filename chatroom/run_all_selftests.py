"""跑全部 *_selftest.py，逐个报结果。只在本机手动用，不进 CI。"""
import glob, os, subprocess, sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))
files = sorted(glob.glob("*_selftest.py"))
# codex_live_selftest 要拉真 codex、真联网，还会花额度：手动跑，不进默认集合
SKIP = {"codex_live_selftest.py"}
only = sys.argv[1:] or [f for f in files if f not in SKIP]
bad = []
for f in only:
    try:
        out = subprocess.run([sys.executable, f], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        print(f"TIMEOUT {f}"); bad.append(f); continue
    tail = (out.stdout.strip().splitlines() or [""])[-1]
    ok = out.returncode == 0
    print(f"{'PASS' if ok else 'FAIL'} {f}: {tail[:110]}")
    if not ok:
        bad.append(f)
        print("   --- stderr/stdout tail ---")
        print("\n".join(((out.stdout or "") + (out.stderr or "")).strip().splitlines()[-14:]))
print("\n失败：", bad or "无")
