#!/usr/bin/env bash
# Rebuild the embedded Tailscale client AAR.
# Requires Go, gomobile, Android SDK + NDK, and `gomobile init` already done.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p "../app/libs"

# Android 的 SELinux 不允许 app 开 NETLINK_ROUTE socket，tailscale 的 netmon.New()
# 枚举网卡必然失败（netlinkrib: permission denied），tsnet 直接起不来，界面上
# 只会一直显示「Tailscale 没启动成功，正在重试」。把 tailscale 拷一份出来打补丁。
#
# 不用 `go mod vendor`：vendor 只收本模块编译用到的包，gomobile 自己要用的
# golang.org/x/mobile/bind/java/Seq.java 不在里面，bind 会报
# "failed to open .../vendor/golang.org/x/mobile/bind/java/Seq.java"。
# 改 module cache 也不行：那是全局共享且只读的，还会破坏其他构建。
# 拷出来 + replace 到本地目录，是唯一不影响别人的做法。
echo "[0/3] 准备打补丁的 tailscale 源码"
# 上一次构建可能留下 replace，先撤掉，否则 list 出来的是打过补丁的那份
go mod edit -dropreplace tailscale.com 2>/dev/null || true
go mod download tailscale.com
TS_DIR="$(go list -m -f '{{.Dir}}' tailscale.com)"
rm -rf ./tailscale-patched
cp -R "$TS_DIR" ./tailscale-patched
chmod -R u+w ./tailscale-patched
python3 ./patch-netmon-android.py ./tailscale-patched
go mod edit -replace "tailscale.com=./tailscale-patched"
# 注意：这行会改 go.mod。CI 里无所谓；本地跑完记得 git checkout go.mod 恢复。

echo "[1/3] 编 AAR"
gomobile bind -v -target=android -androidapi 24 \
  -javapkg com.agentroom.app.ts \
  -o "../app/libs/tsnetbridge.aar" .

ls -lh "../app/libs/tsnetbridge.aar"
