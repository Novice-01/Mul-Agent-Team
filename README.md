# Mul-Agent-Team

在手机上发一句话，家里电脑上的多个 AI agent 同时收到、各自执行、把结果回传到同一个聊天室。

不依赖任何 IM 平台，不占用公网端口，所有对话落本地数据库。

当前版本：**2.2.1**（版本号见 `VERSION`，变更记录见 `CHANGELOG.md`）。

## 下载安装

从 [Releases](https://github.com/Novice-01/Mul-Agent-Team/releases/latest) 下载对应平台的包：

| 平台 | 文件 | 怎么用 |
|---|---|---|
| Windows | `AgentRoom-<版本>-win64.zip` | 解压，双击 `AgentRoom.exe`。不用装 Python，配置和数据库在 `%LOCALAPPDATA%\AgentRoom` |
| macOS | `AgentRoom-<版本>-mac.dmg` | 拖进「应用程序」，双击即用。自带 Python 运行时和依赖，不需要装 Python，不需要联网装依赖 |
| 安卓 | `AgentRoom-<版本>.apk` | 拷到手机安装（允许安装未知来源）。首次启动登录 Tailscale、填服务端邮箱后自动发现服务端 |

三端的包总是同一版本、同时产出（CI 一次打齐），所以文件名里的版本号永远是当前
`VERSION`。装哪个平台都不用管别的平台跟没跟上。

> **macOS 第一次打开会被系统拦一次**，提示「Apple 无法验证"Agent Room"是否包含可能危害 Mac 安全或泄漏隐私的恶意软件」。这不是病毒，是没交苹果的签名钱。任选一种放行：
>
> ```bash
> xattr -cr "/Applications/Agent Room.app"    # 最省事
> ```
>
> 或者「系统设置 → 隐私与安全性 → 仍要打开」（macOS 15 起右键「打开」已不再生效）。
>
> **为什么绕不过去**：下载的包会被打上 `com.apple.quarantine` 标记，Gatekeeper 对「有标记 + 没有 Developer ID 签名」的组合一律拦截；本项目的包是 PyInstaller 的 ad-hoc 签名，所以中招。**Homebrew 也不管用**——`brew install --cask` 装出来的包同样带隔离标记（本机的 Inkscape、Clash Verge 都有），它们能开只是因为签名并公证过。
>
> 要让所有人双击即开，唯一办法是 Apple Developer Program（$99/年）+ Developer ID 签名 + `notarytool` 公证。

macOS 有两个包，别搞混：

| | 体积 | 首次启动 | 换机器 / 断网 |
|---|---|---|---|
| 薄壳包（`build_mac.py` 打的） | ~1 MB | 要联网装依赖，**要求本机 Python ≥ 3.10** | 装不上 |
| 自包含包（`packaging/frozen_mac/build.sh` 打的） | ~75 MB | 直接开 | 照常可用 |

只要源码就 clone 仓库；只要安装包就去 Releases，**二进制不进版本库**。

## 用 Tailscale 登录（免口令）

服务端 `config.json` 里把鉴权切到 tailnet 身份：

```json
"auth": {
  "mode": "tailscale",
  "allowed_users": ["你的邮箱@example.com"],
  "cache_seconds": 10
}
```

`mode` 三种取值：`token`（默认，向后兼容）、`tailscale`（只认 tailnet）、
`both`（任一种通过）。`allowed_users` 留空表示同 tailnet 任何成员都行。

手机侧 App 自带 Tailscale 节点（不用装官方 App），登录同一账号后按邮箱自动发现
服务端，不用填 IP / 域名，链路是 WireGuard 加密的，也不用开公网端口或复制口令。

服务端靠 `tailscale status --json` 认人，查不到就拒绝（fail closed）——
Tailscale 没装或没登录时不会悄悄放行。本机控制台仍然只认 127.0.0.1。

注意：**用 tailnet 直连时不要再叠 `tailscale serve` / `funnel`**，
反代到 127.0.0.1 会让「按来源 IP 判身份」失效。

### 手机不想装官方 Tailscale App

v2.0.2 起可以把客户端内嵌进 APK，体验跟 Moke 一样：App 设置里勾
「应用内 Tailscale（不装官方 App）」→ 点「登录 / 重新登录」→ 浏览器弹认证 →
认证完回到 App，状态栏显示节点 IP。服务端地址仍然是 `100.x...:8090` 或 MagicDNS。

实现上：Go 的 `tsnet` 节点跑在 App 进程里，开一个只监听 127.0.0.1 的 HTTP 代理，
OkHttp（含 WebSocket）走这个代理进 tailnet。不占系统 VPN 槽位，
登录状态存在 App 私有目录，重启不用重新认证。代价是 APK 约 21 MB（只保留 arm64-v8a 一种 ABI）。

**不用填服务器地址**：设置页填服务端 tailnet 邮箱、登录 Tailscale 后点「发现服务端」，
App 会在 tailnet 里按邮箱筛出候选设备并逐个探活 8090，找到就自动填好地址。
手动地址收在「高级」里，只在自动发现不可用时用。

**应用内检查更新**：启动和切回前台时查 GitHub 最新 Release（24 小时节流），
有新 APK 就在 App 内下载（带进度、可取消），下完校验包名再调起系统安装器，
不跳浏览器。GitHub 只是下载源；Android 不允许普通应用静默安装，最后那一下
仍由系统安装器确认。设置页也能手动查。更新检查走系统网络，
不走只通 tailnet 的内嵌代理。

`android/app/libs/tsnetbridge.aar` 是构建产物，不进版本库。要重新生成：

```bash
cd android/tsnetbridge
./build-aar.sh          # 需要 Go + gomobile + Android NDK，先跑过 gomobile init
```

Go 侧版本固定在 `go.mod`（tailscale.com v1.106.1）。

### 设备配对（推荐，v2.0.3 起）

不要再手抄全局 token。流程是：

1. 服务端 `config.json` 设 `auth.mode = "tailscale"`，`allowed_users` 填**你自己的登录邮箱**。
2. 服务端本机打开控制台 → 概览 → 「设备配对」 → 点「生成配对码」（8 位，5 分钟有效，单次）。
   卡片上同时显示本机的 tailnet 邮箱。
3. 手机设置里登录应用内 Tailscale，「服务端 tailnet 邮箱」填第 2 步显示的邮箱，
   点「发现服务端」让 App 自动找到那台机器，配对码填进去，点「配对这台设备」
   （自动发现不可用时再展开「手动指定地址」）。
4. App 会先核对目标设备的 Tailscale 邮箱；不一致就**不发送配对码**，直接拒绝连接。
   校验通过才 exchange 出一把设备令牌，存进 Android Keystore。
5. 之后所有请求用这把设备令牌。面板的「设备配对」卡片能列出设备并逐个撤销，
   撤销后那台手机立刻失去控制权限。

服务端从对端 tailnet IP 自己推身份，不接收客户端声称的邮箱——声称的谁都能编。
配对码单次、短时，并且只在身份校验通过后才发送。

**撤销不会把门打开**：第一次配对成功就写下持久标记，此后所有连接都必须带设备令牌，
即使把设备全撤销也不会退回「白名单成员直接进」。要回到初始状态，只能在面板上点
「清空所有设备并重置配对」，这一步会连标记一起清掉、所有旧令牌同时作废。

**安全底线**（破一条就不成立）：
- `allowed_users` 不能留空，留空 = tailnet 里任何成员都能控制这台机器
- 不要开 `tailscale serve` / `funnel`，反代来源变成 127.0.0.1 会绕过校验
- Tailscale 账号开 MFA，别人用你的账号登录等于你
- 面板接口始终只认本机 127.0.0.1，因为改 `codex_cmd` 等于在这台机器上执行命令

## 它解决什么

Codex、WorkBuddy、Antigravity 各是一个独立应用，彼此不通信，人不在电脑前就没法推进。
这个项目做了一件事：**把它们接进同一个房间，用手机遥控**。

- 手机是唯一的输入口
- 服务端是唯一的调度中心（任务队列、超时催办、超时改派）
- agent 是被调度的执行端

## 目录结构

```
chatroom/      共享内核：服务、调度、会话适配、CDP 驱动、面板接口、手机端页面
server-win/    Windows 服务端：安装、开机自启、无窗口启动、打包 exe
server-mac/    macOS 服务端：安装、launchd 自启、AgentRoom.app
android/       安卓客户端：原生 Kotlin，界面参考 t3code（无气泡时间线 + 深色）
packaging/     发行包构建脚本：build_mac.py 薄壳包，frozen_mac/ 自包含包（PyInstaller）
wecom-bridge/  企业微信桥：在企业微信里发指令，结果推到群里
```

**为什么服务端不拆成两份代码**：`server-win/` 和 `server-mac/` 里只有平台那一层
（入口、安装、自启、打包、数据目录），业务逻辑全在 `chatroom/`。
两边各复制一份 3500 行，改一处忘一处是必然的——之前那个 `#!/bin/sh` 的自测
只在 macOS 上能跑，就是这么来的。两个目录各自带 `sync-core` 脚本，
发布时把内核复制进 `./core`，目录就能单独拷走。

## 快速开始

**Windows**：双击 `server-win\install.bat`，之后双击 `server-win\AgentRoom.vbs`
开控制台。数据在 `%LOCALAPPDATA%\AgentRoom`。

**macOS**：`cd server-mac && ./install.sh`，之后 `./start.sh`
（或 `./build-app.sh` 生成可双击的 `AgentRoom.app`）。数据在
`~/Library/Application Support/AgentRoom`。

**安卓**：装 Releases 里的 APK，或 Android Studio 打开 `android/` 后 Run。
首次启动填「地址 + 口令」，口令在控制台「概览 → 访问口令」里复制。

**只想要最轻的方式**（不开原生窗口，纯网页）：直接跑内核：

```bash
cd chatroom
./install.sh && ./start.sh        # macOS / Linux
install.bat && start.bat          # Windows
```

手机访问需要隧道（Tailscale 最省事）：

```bash
tailscale funnel --bg 8090
```

然后手机打开 `https://你的地址/?token=你的口令`，加到主屏即可；装了安卓 App
就把这个 `https://` 地址填进 App。

## 发布

**改动要么三端一起改完，要么先别改。** 三端共用 `chatroom/` 这一份内核，
发版时由 GitHub Actions 一次把 mac（dmg + tar.gz）、Windows（zip）、安卓（apk）
都打出来挂到同一个 Release 上：改完 `VERSION` 打个 tag 就行，具体步骤见
[RELEASE.md](RELEASE.md)。

同一套工作流也能在 Actions 页面手动跑（只出包、不动 Release），用来验证构建。

### 打自包含包（macOS，推荐发布用）

薄壳包的代价是「安装完成 ≠ 能用」：首次双击才建 venv、从 PyPI 拉依赖，断网或
本机 Python 太旧（macOS 自带 3.9，而 `mcp` 要求 ≥ 3.10）就失败。自包含包把这些
全打进 `.app`，双击即用：

```bash
cd packaging/frozen_mac
./build.sh            # 产出 dist/Agent Room.app
./build.sh --dmg      # 顺便产出 dist/AgentRoom-<版本>-mac.dmg
```

脚本会自己选 Python（≥ 3.10）、补 `pyinstaller` 和运行时依赖、把 `chatroom/`
同步成 `core/`、再交给 PyInstaller。`core/` 和 `app_main.py` 都是生成物，已被
`.gitignore` 排除；`agentroom.spec` 是打包配置，进仓库。

同一个二进制干两件事，MCP 注册可以直接指向它（不用再依赖 venv）：

```jsonc
"command": "~/Applications/Agent Room.app/Contents/MacOS/AgentRoom",
"args": ["--mcp", "--agent", "workbuddy"],
"env": { "CHATROOM_CONFIG": "~/Library/Application Support/AgentRoom/config.json" }
```

打包时踩过的两个坑，改 spec 前先看一眼：`mcp` 的 CLI 子包 import 时强依赖
`typer`，缺了会让 `collect_all("mcp")` 直接崩；`server-mac/app.py` 启动时要确认
`(bundle)/core/server.py` 存在，否则 `SystemExit`，所以整个 `core/` 必须作为
data 打进去（`sys._MEIPASS/core` 正是它找的第一个位置）。

## 三种通道

三个 agent 的接入能力不同，所以分三种驱动：

| Agent | 通道 | 原理 | 延迟 |
|---|---|---|---|
| Codex | cdp | 开调试端口，直接读写 Codex 对话界面的 DOM | 秒级 |
| Antigravity | cdp | 开调试端口，直接读写 IDE 的 DOM | 秒级 |
| WorkBuddy | cooperative | 会话挂 MCP 工具自己来取（可在面板一键切成 cdp） | 约 1 分钟 |

三者都可以走 CDP，操作方式一样：带 `--remote-debugging-port` 启动，
选择器用 `drivers/probe.py` 自动探测。命令行 `codex exec` 那套（duplex）
仍可用作退路：在 `config.json` 里把 `session_mode.codex` 改回 `duplex`。

Codex 没有独立的 `.app`，面板没法替它退出重启。自己带调试端口打开对话界面后，
在面板点「只重新探测」即可；9224 端口不通时面板会提示该怎么做。

**切换通道不用开终端**：面板 →「成员绑定」→ 对应成员卡片 →「一键接管」，
后端会自己退出应用、带上原来的启动参数（比如 Antigravity 的 `--proxy-server`）
加调试端口重启、等你点开一个对话、探好选择器、写进配置并热重载。
换过对话窗口就点「只重新探测」，不用再重启。

## 服务端会替你做什么

- **派活**：普通发言只进房间；`/c` `/w` `/a` 显式指定成员才建任务并执行，没有「全体」
- **判离线**：5 分钟没心跳标记掉线
- **催办**：3 分钟没人领，房间里提醒一句
- **改派**：15 分钟还没人领，自动转给兜底 agent
- **判死**：领走 30 分钟没回音，判失败并说明（改派只救排队中的，卡在运行中的靠这条）
- **守结果**：改派之后旧执行者的回执不会覆盖任务状态，避免「谁最后写谁算」
- **拦截**：`rm -rf`、`git push --force` 这类先拦下，回 `yes` 才执行

它做不到的事只有一件：**叫醒一个没有入站接口的会话**。

Antigravity 本身没有"接收外部消息"的 API，我们是用 CDP 直接操作它的界面（模拟人打字），
所以能连上的前提是：**它带着调试端口启动、对话面板已打开、选择器没失效**。
任一条不满足就会退回队列，超时后改派给 Codex。

## 客户端

- **安卓 App**：`android/`，原生 Kotlin（不是套壳 WebView），消息渲染、连接和重试都是原生的。
  `@Codex 跑一遍测试` 会自动转成 `/c 跑一遍测试`，只发给 Codex；不带斜杠的发言不会派活。
  任务结束会弹通知：前台服务挂一条「保持连接中」，进程不被系统冻住，切到别处也能收到；
  设置里可以关掉（省电，但退到后台就断开、不提醒）。没有 FCM，所以进程被杀之后收不到——
  这是这个架构的边界，不是开关没打开。
- **桌面控制台**：服务端本机的原生窗口（`/panel`），管配置、任务、会话绑定、自检、日志。
  它锁死在 loopback 来源——能改 `codex_cmd` 等于能执行命令，所以只能在那台电脑上开。
  手机浏览器那个聊天页已经删了（`/` 只回一句「请用 App」）：唯一的手上界面是 App，
  电脑上排查问题还是开这个控制台。

## 消息保真

Agent 的回复在手机上是**按原本的样子**显示，不是把纯文本倒过去：

- 标题、加粗、行内代码、列表层级、表格、代码块、链接地址都保留；
  代码块的缩进和 Tab 原样不动，等宽显示、不折行、可横向滑动、可整段复制。
- 代码块带语言标签和一键复制；表格按列对齐；链接可点。
- 工具调用（跑了什么命令、改了哪个文件、退出码）折叠在「执行过程」里，默认收起，
  正文保持干净但过程不丢。
- 每条富文本消息都能切到**「查看原文」**——渲染总有出错的可能，原文永远是兜底。
- 超长回复（1200 字或 24 行以上）默认收起，底下给「展开全文（N 字）」。
  **折叠不是截断**：全文一直在本地，展开不重新请求；存库和接口给的也始终是原文。
  流式输出期间不折叠，跟着看结尾；说完了才收起来。
- 列表顶端可以「加载更早的消息」，一页 60 条。用消息 id 当游标，不是页码——
  翻的时候新消息还在进来，页码会重复或漏项。加载后视点留在原来那条。
- agent 交上来的文件会显示成一张卡片：文件名、大小、谁给的、属于哪条任务。
  点「下载」拿到本体，纯文本还能点「预览」，图片会先显示缩略图、点一下看原图。
  命令的完整输出和改动过的文件也会自动落盘，折叠在「执行过程」里给下载入口。

## 产物

文件本体存在服务端的 `artifacts/` 目录，消息里只有 id——WS 帧要小，
重连时也不该把几 MB 的文件重放一遍。下载走带 token 的 HTTP 接口，
不是裸静态目录；单个上限 50MB。

agent 想主动交文件，在自己的会话里调 MCP 工具 `room_upload(path)` 即可；
命令行等价写法是 `python agent_client.py --agent <名字> upload <路径>`。
HTML / SVG 一律不内联预览，避免 agent 输出里的脚本变成 XSS。
图片按文件头识别（不看扩展名），缩略图按 id 缓存在服务端；
装了 Pillow 会降采样到 480px，没装就退回原图预览，功能不中断。
- agent 还没开始吐字、或者中途停住想事情（跑命令、推理）时，消息下方是一行**「执行中」**；
  一有内容就让位给正文。静默超过 1.5 秒才会亮，字在流动时不会闪。

服务端存消息时带一个 `fmt` 字段（`markdown` / `plain`），渲染方式由服务端声明，
客户端不靠猜。流式输出期间走纯文本，答完再整体渲染一次（半截的代码围栏会让样式反复横跳）。

富文本抽取依赖目标页面的标签结构，默认开启；真机上如果抽取结果不对，
可以在配置里写 `"structured": false` 退回纯文本，其余能力不受影响。

危险协议（`javascript:` 等）在数据层和渲染层各拦一次；图片退化成文字占位，
不加载远程资源——否则一条回复就能被用来探测这台机器在不在线。

## 数据

全部在 `chatroom.db`（SQLite），四张表：`messages` / `tasks` / `events` / `agent_state`。
重启不丢，历史就是聊天记录。

桌面版把数据放在用户目录（见上面「快速开始」），代码目录可以只读，升级只换程序。

## 自测

```bat
cd chatroom
python selftest.py             :: HTTP：分发、拉取、回信、危险拦截
python mcp_selftest.py         :: MCP：列工具、真实调用
python scheduler_selftest.py   :: 调度器：催办与改派
python claim_selftest.py       :: 任务凭据：一条任务只归一个会话，交结果要对得上
python lease_selftest.py       :: 会话租约：同一身份同一时刻只放一个活跃会话
python drivers_selftest.py     :: CDP 驱动：注入、点发送、增量读取
python antigravity_selftest.py :: 全链路：发消息 → 操控面板 → 回复进房间
python fidelity_selftest.py    :: 消息保真：结构转换、老库迁移、fmt 往返
python panel_selftest.py       :: 控制台接口：权限隔离、配置读写、绑定、任务
```

## 说明

- 仓库不含任何个人配置、访问口令或对话数据（见 `.gitignore`）
- 服务端默认只监听本机，对外通过隧道暴露；调试端口务必只绑 `127.0.0.1`
