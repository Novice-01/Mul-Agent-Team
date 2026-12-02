#!/usr/bin/env python3
"""给 vendor 里的 tailscale 打一个 Android 专用补丁。

## 为什么需要

Android 的 SELinux 不允许普通 app 直接开 NETLINK_ROUTE socket，Go 标准库的
net.Interfaces() 于是报：

    route ip+net: netlinkrib: permission denied

tailscale 的 netmon.New() 在启动时就要枚举网卡，拿不到就返回错误，
tsnet.Server.Start() 跟着失败。App 上看到的就是「Tailscale 没启动成功，
正在重试」——而且是永远重试，因为每一次都会在同一个地方失败。

## 改什么

tsnet/tsnet.go 里这段：

    s.netMon, err = netmon.New(sys.Bus.Get(), tsLogf)
    if err != nil {
        return err
    }

改成失败时降级。tailscale 自己留了 netmon.NewStatic()，注释写得很明白：

    NewStatic returns a Monitor that's a one-time snapshot ... It doesn't fail
    if the network state can't be read, such as in sandboxes without netlink
    access. ... userspace-only programs that don't need to react to network
    changes.

tsnet 就是 userspace 网络栈（netstack），不靠系统路由表转发，正合这一条。
代价是拿不到默认网关和本机 IP，P2P 直连可能退化成 DERP 中继，但对房间这种
低频请求完全够用；换来的是节点能起来。

## 前置条件

传参指定 tailscale 源码目录（`build-aar.sh` 会先从 module cache 拷一份出来）。
不传参时退化成 vendor 路径，供手工排查用。
"""

import pathlib
import sys

# 传参时是「tailscale 模块根目录」，不传时是 vendor 里的位置
if len(sys.argv) > 1:
    TARGET = pathlib.Path(sys.argv[1]) / "tsnet" / "tsnet.go"
else:
    TARGET = pathlib.Path("vendor/tailscale.com/tsnet/tsnet.go")

OLD = """\ts.netMon, err = netmon.New(sys.Bus.Get(), tsLogf)
\tif err != nil {
\t\treturn err
\t}
"""

NEW = """\ts.netMon, err = netmon.New(sys.Bus.Get(), tsLogf)
\tif err != nil {
\t\t// Android: SELinux 禁止 app 开 NETLINK_ROUTE socket，netmon.New 枚举网卡
\t\t// 必然失败（netlinkrib: permission denied）。tsnet 是 userspace 网络栈，
\t\t// 不需要响应系统网络变化，降级成一次性快照继续启动。
\t\ttsLogf("tsnet: netmon.New failed (%v); falling back to static snapshot", err)
\t\ts.netMon = netmon.NewStatic()
\t}
"""


def main() -> int:
    if not TARGET.exists():
        print(f"[FAIL] 找不到 {TARGET}，先跑 go mod download 或检查参数")
        return 1

    src = TARGET.read_text(encoding="utf-8")

    if "netmon.NewStatic()" in src:
        print("[SKIP] 补丁已经打过了")
        return 0

    if src.count(OLD) != 1:
        print(f"[FAIL] 目标片段出现 {src.count(OLD)} 次（期望 1 次），"
              "tailscale 源码结构变了，需要重新核对补丁")
        # 把附近的行打出来，方便下次改
        for i, line in enumerate(src.splitlines(), 1):
            if "netmon.New(" in line:
                print(f"  {TARGET}:{i}: {line}")
        return 1

    TARGET.write_text(src.replace(OLD, NEW), encoding="utf-8")
    print(f"[OK] 已给 {TARGET} 打补丁：netmon.New 失败时降级成 NewStatic()")
    return 0


if __name__ == "__main__":
    sys.exit(main())
