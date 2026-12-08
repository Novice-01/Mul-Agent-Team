# 发布流程

规矩只有一条：**改动要么三端一起改完，要么先别改。** 三端共用同一份内核
（`chatroom/`），剩下的界面/打包层各写各的。发版时三端资产同一次出齐，
版本号同源，README 的下载表跟着换。

## 一、三端到底共享什么

| 目录 | 谁在用 | 改了要不要三端重发 |
|---|---|---|
| `chatroom/` | 三端全部（Windows/mac 直接跑它，安卓走同一套 HTTP/WS 协议） | **要** |
| `server-mac/`、`server-win/` | 各自的入口：数据目录、开机自启、打包 | 改谁发谁 |
| `android/`（Kotlin） | 安卓客户端 | 改了要重发 apk |
| `packaging/frozen_mac/` | macOS 自包含包 | 改了要重发 dmg |

`server-win/core/` 和 `packaging/frozen_mac/core/` 都是 `chatroom/` 的**同步副本**
（`sync-core.bat` / `rsync`），不进版本库。别在那儿改代码，改完下次打包就没了。

判断某个改动要不要三端重发，看它动了 `chatroom/` 没有。动了就是三端的事。

## 二、改完先本地自测

共享内核的改动，至少跑这些（都在 `chatroom/` 下，用 python3.10+）：

```bash
cd chatroom
python selftest.py            # 服务端：任务、调度、消息
python drivers_selftest.py    # CDP 驱动：真 Chrome 跑 mock 页面（12 项，含占位气泡）
python antigravity_selftest.py # CDP 全链路：派活、模拟点击、回复落库、同 agent 并发排队
python fidelity_selftest.py   # 消息保真：结构转换、markdown 渲染
python version_selftest.py    # 版本号三段比较规则与 VERSION 格式
python binding_selftest.py    # 会话绑定：thread id、通道切换、codex 的 cdp 改判（10 项）
python codex_takeover_selftest.py # Codex 一键接管：选会话、拉 daemon、拒绝过期 id、名字优先（5 项）
python room_context_selftest.py   # 派活前缀：off 原话直发 / brief / full / CDP 不受影响（4 项）
```

驱动和界面类的 bug，**先补一条能复现的用例再加修复**——否则下次改别的地方
又会退回去（`(无输出)` 就是这么来的：修过一次，换个形态又犯）。

## 三、发版

1. 改 `VERSION`（唯一版本来源，安卓 `versionName` 也从这儿读）
2. 在 `CHANGELOG.md` 顶部加 `## [x.y.z] - 日期`，写清"病因 + 修法"，别只写"修复若干问题"
3. 提交并推 main
4. 打 tag 并推：

```bash
git tag v2.2.1 && git push origin v2.2.1
```

推 tag 会触发 `.github/workflows/release.yml`，四个 job：

| job | 跑在哪 | 产物 |
|---|---|---|
| `meta` | ubuntu-latest | 读 `VERSION`，判断这次是 tag 还是手动跑 |
| `mac` | macos-latest | `AgentRoom-<ver>-mac.dmg`、`-mac.tar.gz`（PyInstaller 自包含，内含 Python） |
| `win` | windows-latest | `AgentRoom-<ver>-win64.zip`（PyInstaller，含 python 运行时） |
| `android` | ubuntu-latest | `AgentRoom-<ver>.apk`（现编 tsnet 的 AAR + gradle assembleDebug） |
| `publish` | ubuntu-latest | 最后统一建 Release，`needs` 上面三个 |

**三段齐发是硬规矩，不是倡议。** 前三个 job 只上传 artifact，不碰 Release；
`publish` 要等 mac / win / android 全绿才启动（任何一个失败，这个 job 直接被跳过）。
它自己也是分步收口的：

1. 攒齐四个文件，缺一个就 `exit 1`
2. `gh release create --draft` 建**草稿**（草稿不进 `releases/latest`，App 查不到，
   不会提示一个下不下来的新版本）
3. `gh release upload --clobber`
4. 数远端资产，等于 4 才 `--draft=false` 转正

所以「Release 上出现了这版，但 dmg 还没地方下」这种情况在结构上不可能再发生。
v2.6.36 之前是三个 job 各自挂文件，mac 还在排队时 Release 就以「只有 apk + win」
的样子公开了——这就是改成单一 `publish` 的原因。

想先验证构建、不想动 Release：Actions 页面手动 `Run workflow`。
这种情况只出 artifact，不上传（工作流里按 `refs/tags/v*` 判断）。

### 卡住了怎么办

GitHub 的 macOS 运行器是共享池，**排队排多久不受控制**（v2.2.1 那次排了 60 分钟
还没 `started`，同时 win / android 早就绿了）。判断方法：

```bash
gh api "/repos/<owner>/<repo>/actions/runs/<run-id>/jobs" \
  -q '.jobs[] | "\(.name) \(.status) started=\(.started_at)"'
```

`queued` 且 `started=null` 超过 10 分钟，就别等了——**本机就是 Mac，dmg 自己打**：

```bash
cd packaging/frozen_mac && ./build.sh --dmg          # ≈ 3 分钟，出 dist/*.dmg
cd dist && COPYFILE_DISABLE=1 tar -czf AgentRoom-<ver>-mac.tar.gz "Agent Room.app"
```

上传**必须直连**。`uploads.github.com` 走代理时 TLS 握手就要 5 秒，
32 MB 传 10 分钟都传不完；直连 632 KB/s，一分钟内结束。
`gh` 也认 `NO_PROXY`，把它单独排除掉就行（比裸 curl 省事，会自己找 release）：

```bash
HTTPS_PROXY=http://127.0.0.1:10809 NO_PROXY=uploads.github.com \
  gh release upload v<ver> AgentRoom-<ver>-mac.dmg AgentRoom-<ver>-mac.tar.gz
```

要自己控速/看进度时才用 curl：

```bash
TOKEN=$(gh auth token)
curl -sS --noproxy '*' -X POST -H "Authorization: token $TOKEN" \
  -H "Content-Type: application/octet-stream" --data-binary @AgentRoom-<ver>-mac.dmg \
  -w "\nHTTP=%{http_code} speed=%{speed_upload}B/s\n" \
  "https://uploads.github.com/repos/<owner>/<repo>/releases/<release-id>/assets?name=AgentRoom-<ver>-mac.dmg"
```

**排队中的 job 可能被平台直接取消**（2026-12-08 的 v2.6.36 就这样：`mac` job
`conclusion=cancelled`、`steps=0`、`runner_name` 为空，即从头到尾没拿到机器）。
这不是构建失败，别急着重跑整个 run——重跑会把已经传上去的资产再传一遍。

三端齐发之后，这种情况的结果是**根本没有 Release**（`publish` 因为 mac 没绿被跳过，
见 v2.6.38：`mac: cancelled` → `publish: skipped` → `release not found`）。这时不要
跳过 mac 直接发三件，按 CI 里 `publish` 同样的四步手工收口：

```bash
V=2.6.38
gh run download <run-id> -n apk -D /tmp/rel && gh run download <run-id> -n win -D /tmp/rel
cp packaging/frozen_mac/dist/AgentRoom-$V-mac.{dmg,tar.gz} /tmp/rel/     # 本机打的那份
gh release create v$V --draft --verify-tag --notes-file /tmp/rel/body.md
gh release upload v$V /tmp/rel/AgentRoom-$V.apk /tmp/rel/AgentRoom-$V-win64.zip \
  /tmp/rel/AgentRoom-$V-mac.dmg /tmp/rel/AgentRoom-$V-mac.tar.gz --clobber
gh release view v$V --json assets -q '.assets | length'    # 必须等于 4
gh release edit v$V --draft=false
```

`gh release create` 要在仓库目录里跑（它要解析 tag）；`--notes-file` 用和前几版
一样的办法从 `CHANGELOG.md` 抽当前版本段落生成。

两个坑：① `gh release upload --clobber` 是**先删后传**，中途被中断会在 Release 上
留下 `state=starter` 的半成品——同名再传会 422，必须先用
`gh api -X DELETE /repos/<o>/<r>/releases/assets/<id>` 删掉；② 传完先取消那个卡住的
run，免得它哪天突然启动又去抢同名资产。

## 四、发完核对

```bash
gh release view v<ver> --json assets -q '.assets[] | "\(.name)  \(.size)"'
```

四件齐全，大小对得上本地 `dist/`。mac 端本机再走一遍：

```bash
xattr -cr "/Applications/Agent Room.app"   # 未签名，首次打开会被 Gatekeeper 拦
```

Windows 的 exe 和安卓的 apk，CI 只保证"编得出来、语法/链接没问题"，
**真机第一次启动还得人点一次**——碰到"双击没反应"这种，只有人眼能发现。

## 五、为什么不在本机一把梭

- Windows exe 只能在 Windows 上打（PyInstaller 不跨平台）
- apk 要 JDK 17 + Android SDK + NDK + Go（`tsnetbridge` 要 gomobile bind）
- dmg 要 macOS 的 hdiutil

一台机器凑不齐三套。所以本地只负责 mac 的验证，正式出包交给 CI——
这条流水线是"三端一起改"唯一能长期成立的落地方式。
