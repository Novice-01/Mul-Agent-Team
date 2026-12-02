#!/usr/bin/env bash
# Rebuild the embedded Tailscale client AAR.
# Requires Go, gomobile, Android SDK + NDK, and `gomobile init` already done.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p "../app/libs"

# Android 的 SELinux 不允许 app 开 NETLINK_ROUTE socket，tailscale 的 netmon.New()
# 枚举网卡必然失败（netlinkrib: permission denied），tsnet 直接起不来，界面上
# 只会一直显示「Tailscale 没启动成功，正在重试」。vendor 一份依赖，把
# 「失败即 return」改成「降级成静态快照」再编。详见 patch-netmon-android.py。
# vendor/ 是构建产物、不进版本库，所以每次都要重新生成 + 重新打补丁。
unset GOFLAGS
go mod vendor
python3 ./patch-netmon-android.py
export GOFLAGS="-mod=vendor"

gomobile bind -v -target=android -androidapi 24 \
  -javapkg com.agentroom.app.ts \
  -o "../app/libs/tsnetbridge.aar" .

ls -lh "../app/libs/tsnetbridge.aar"
