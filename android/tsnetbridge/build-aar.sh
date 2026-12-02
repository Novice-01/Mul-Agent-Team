#!/usr/bin/env bash
# Rebuild the embedded Tailscale client AAR.
# Requires Go, gomobile, Android SDK + NDK, and `gomobile init` already done.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p "../app/libs"

# 这里不再给 tailscale 打补丁了。
#
# 早先的做法是拷一份 tailscale、把 netmon.New() 的「枚举网卡失败就 return err」
# 改成降级成 netmon.NewStatic()。那只是在绕路：快照里没有任何网卡，下游
# magicsock 拿到空状态全靠运气（实测直接把整个进程带走了，打开就闪退）。
#
# 正确做法在 bridge.go 里：blank import tailscale.com/feature/androidbin。
# 网卡枚举被系统拒绝时，它用「拨一个 UDP socket 让内核挑出口地址」的办法造
# 一个合成网卡——和 tailscaled 在 Android 上跑的是同一套官方代码。所以依赖
# 用原版即可，不需要 replace，也不需要构建期补丁。

echo "[1/2] 编 AAR"
gomobile bind -v -target=android -androidapi 24 \
  -javapkg com.agentroom.app.ts \
  -o "../app/libs/tsnetbridge.aar" .

echo "[2/2] 产物"
ls -lh "../app/libs/tsnetbridge.aar"
