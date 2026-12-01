#!/usr/bin/env bash
# Rebuild the embedded Tailscale client AAR.
# Requires Go, gomobile, Android SDK + NDK, and `gomobile init` already done.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p "../app/libs"

gomobile bind -v -target=android -androidapi 24 \
  -javapkg com.agentroom.app.ts \
  -o "../app/libs/tsnetbridge.aar" .

ls -lh "../app/libs/tsnetbridge.aar"
