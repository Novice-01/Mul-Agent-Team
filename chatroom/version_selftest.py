"""版本比较规则的边界检查。

UpdateChecker.newer() 是 Kotlin 实现，这里用等价逻辑把「什么算新版本」
钉死，免得改 VERSION 或打 tag 时把用户弹窗刷屏：
  2.5.1 > 2.5.0、2.10.0 > 2.9.0（不能按字符串比）、
  同版本不提示、预发布后缀不影响、解析不出来一律不提示。

运行：python version_selftest.py
"""
from __future__ import annotations

import os
import re


def newer(latest: str, current: str) -> bool:
    def parts(s: str):
        s = s.lstrip("v").split("-")[0]
        nums = [int(x) for x in re.findall(r"\d+", s)]
        return nums[:3] or None

    a, b = parts(latest), parts(current)
    if not a or not b:
        return False
    for i in range(3):
        x, y = (a[i] if i < len(a) else 0), (b[i] if i < len(b) else 0)
        if x != y:
            return x > y
    return False


def check(name: str, got, want) -> None:
    if got != want:
        raise AssertionError(f"{name}: 期望 {want!r}，实际 {got!r}")
    print("  ok ", name)


def main() -> None:
    check("补丁版本算新", newer("2.5.1", "2.5.0"), True)
    check("次版本算新", newer("2.6.0", "2.5.0"), True)
    check("主版本算新", newer("3.0.0", "2.5.0"), True)
    check("两位数不能按字符串比", newer("2.10.0", "2.9.0"), True)
    check("同版本不提示", newer("2.5.0", "2.5.0"), False)
    check("旧版本不提示", newer("2.4.9", "2.5.0"), False)
    check("v 前缀", newer("v2.5.1", "2.5.0"), True)
    check("预发布后缀", newer("2.5.1-beta", "2.5.0"), True)
    check("段数不齐补零", newer("2.5", "2.5.0"), False)
    check("空字符串不提示", newer("", "2.5.0"), False)
    check("乱字符串不提示", newer("nightly", "2.5.0"), False)

    # VERSION 的位置随打包方式变：仓库里在根目录，打包工作区里在 core/ 下，
    # 发布包里又跟 core 同级。写死一层目录只会在换环境时莫名其妙地 FileNotFound。
    here = os.path.dirname(os.path.abspath(__file__))
    ver = ""
    for cand in (os.path.join(here, "VERSION"),
                 os.path.join(here, "..", "VERSION"),
                 os.path.join(here, "..", "..", "..", "VERSION")):
        cand = os.path.abspath(cand)
        if os.path.exists(cand):
            with open(cand, encoding="utf-8") as f:
                ver = f.read().strip()
            break
    check("找得到 VERSION", bool(ver), True)
    check("VERSION 是三段数字", bool(re.fullmatch(r"\d+\.\d+\.\d+", ver)), True)
    print("版本比较自测全部通过，当前 VERSION =", ver)


if __name__ == "__main__":
    main()
