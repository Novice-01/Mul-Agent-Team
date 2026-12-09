"""安卓界面静态自检——不用 SDK 也能跑，卡在「编得过但跑起来是空的/一显示就崩」那一类坑。

背景：2.6.40 给安卓加了 t3code 风格的选择题面板，`activity_main.xml` 里
`<include layout="@layout/ask_panel" android:id="@+id/askPanel"/>` 顺手带了 id。
`<include>` 上的 `android:id` 会把被包含布局**根节点**的 id 覆盖掉
（LayoutInflater.parseInclude 里就是 setId），于是 `ask_panel` 根上的
`askPanelRoot` 在视图树里根本不存在，`findViewById(R.id.askPanelRoot)`
返回 null —— APK 编得过、装得上，一到 agent 出选择题就 NPE，面板永远不出现。
CI 只看编译是否通过，所以这个 bug 一路发到了 2.6.41。

检查项：
  1. `<include android:id>` 不许和「被包含布局根节点的 id」同时被 Kotlin 引用
  2. Kotlin 里引用的 R.id / R.string / R.color / R.drawable / R.layout 必须真实存在
  3. 所有 layout / drawable / values 的 XML 必须是合法 XML

运行：python3 android/check_ui.py
"""

from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "app", "src", "main", "res")
JAVA = os.path.join(HERE, "app", "src", "main", "java")

ROOT_ID = re.compile(r'<([A-Za-z][\w.]*)([^>]*?)android:id="@\+id/([A-Za-z_0-9]+)"', re.S)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def root_id_of(layout_path: str) -> str:
    """被包含布局根节点自己的 id（第一个开标签上的那个）。"""
    head = read(layout_path).lstrip()
    head = re.sub(r"<\?xml[^>]*\?>", "", head).lstrip()
    head = re.sub(r"<!--.*?-->", "", head, flags=re.S).lstrip()
    m = re.match(r'<([A-Za-z][\w.]*)([^>]*)>', head, re.S)
    if not m:
        return ""
    got = re.search(r'android:id="@\+id/([A-Za-z_0-9]+)"', m.group(2))
    return got.group(1) if got else ""


def main() -> int:
    fails: list[str] = []

    # ---- 采集资源池 ----
    ids: set[str] = set()
    layouts: dict[str, str] = {}       # layout 名 -> 文件路径
    for name in sorted(os.listdir(os.path.join(RES, "layout"))):
        if not name.endswith(".xml"):
            continue
        path = os.path.join(RES, "layout", name)
        layouts[name[:-4]] = path
        ids |= set(re.findall(r'@\+id/([A-Za-z_0-9]+)', read(path)))

    strings: set[str] = set()
    colors: set[str] = set()
    for name in os.listdir(os.path.join(RES, "values")):
        if not name.endswith(".xml"):
            continue
        text = read(os.path.join(RES, "values", name))
        strings |= set(re.findall(r'<string name="([A-Za-z_0-9]+)"', text))
        colors |= set(re.findall(r'<color name="([A-Za-z_0-9]+)"', text))

    drawables = {n.rsplit(".", 1)[0] for n in os.listdir(os.path.join(RES, "drawable"))}

    # ---- 1. include 覆盖根 id ----
    for name, path in layouts.items():
        text = read(path)
        for m in re.finditer(r"<include\b([^>]*)/?>", text):
            attrs = m.group(1)
            inc_id = re.search(r'android:id="@\+id/([A-Za-z_0-9]+)"', attrs)
            target = re.search(r'layout="@layout/([A-Za-z_0-9]+)"', attrs)
            if not (inc_id and target):
                continue
            inc_layout = target.group(1)
            if inc_layout not in layouts:
                fails.append(f"{name}: include 了不存在的布局 {inc_layout}")
                continue
            victim = root_id_of(layouts[inc_layout])
            if victim and victim in ids:
                fails.append(
                    f"{name}: <include android:id=\"{inc_id.group(1)}\"> 会覆盖 "
                    f"{inc_layout}.xml 根节点的 id「{victim}」——视图树里就没有 "
                    f"R.id.{victim} 了，按它 findViewById 会拿到 null")

    # ---- 2. Kotlin 引用的资源必须存在 ----
    pools = {"id": ids, "string": strings, "color": colors,
             "drawable": drawables, "layout": set(layouts)}
    for dirpath, _dirs, files in os.walk(JAVA):
        for name in files:
            if not name.endswith((".kt", ".java")):
                continue
            path = os.path.join(dirpath, name)
            text = read(path)
            for kind, pool in pools.items():
                # 排除 android.R.* 和第三方 R.*（material / 依赖库）
                pattern = rf'(?<![A-Za-z0-9_.])R\.{kind}\.([A-Za-z_0-9]+)'
                for ref in set(re.findall(pattern, text)):
                    if ref not in pool:
                        fails.append(f"{name}: R.{kind}.{ref} 不存在")

    # ---- 3. XML 合法性 ----
    for sub in ("layout", "drawable", "values"):
        base = os.path.join(RES, sub)
        for name in sorted(os.listdir(base)):
            if not name.endswith(".xml"):
                continue
            try:
                ET.parse(os.path.join(base, name))
            except ET.ParseError as exc:
                fails.append(f"{sub}/{name}: XML 解析失败 {exc}")

    if fails:
        print(f"安卓界面自检：{len(fails)} 处问题")
        for f in fails:
            print("  -", f)
        return 1

    print(f"安卓界面自检通过：{len(layouts)} 个布局、{len(ids)} 个 id、"
          f"{len(strings)} 条文案、{len(colors)} 个颜色、{len(drawables)} 个图形")
    return 0


if __name__ == "__main__":
    sys.exit(main())
