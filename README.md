# Mul-Agent-Team

在手机上发一句话，家里电脑上的多个 AI agent 同时收到、各自执行、把结果回传到同一个聊天室。

不依赖任何 IM 平台，不占用公网端口，所有对话落本地数据库。

## 它解决什么

Codex、WorkBuddy、Antigravity 各是一个独立应用，彼此不通信，人不在电脑前就没法推进。
这个项目做了一件事：**把它们接进同一个房间，用手机遥控**。

- 手机是唯一的输入口
- 服务端是唯一的调度中心（任务队列、超时催办、超时改派）
- agent 是被调度的执行端

## 两个子项目

| 目录 | 用途 |
|---|---|
| `chatroom/` | 自建聊天室：服务端 + 手机端，三个 agent 同房间协作（主项目） |
| `wecom-bridge/` | 企业微信桥：手机在企业微信里发指令，结果推到群里 |

## 快速开始

Windows：

```bat
cd chatroom
install.bat            :: 建虚拟环境、装依赖、生成随机口令
.venv\Scripts\python.exe doctor.py    :: 环境自检
start.bat              :: 启动
```

macOS / Linux：

```bash
cd chatroom
./install.sh           # 建虚拟环境、装依赖、生成随机口令
.venv/bin/python doctor.py            # 环境自检
./start.sh             # 启动（要原生窗口用 ./start_panel.sh）
```

手机访问需要隧道（Tailscale 最省事）：

```bash
tailscale funnel --bg 8090
```

然后手机打开 `https://你的地址/?token=你的口令`，加到主屏即可。

## 三种通道

三个 agent 的接入能力不同，所以分三种驱动：

| Agent | 通道 | 原理 | 延迟 |
|---|---|---|---|
| Codex | duplex | 服务端拉起 `codex exec --continue`，读 stdout | 秒级 |
| Antigravity | cdp | 开调试端口，直接读写 IDE 的 DOM | 秒级 |
| WorkBuddy | cooperative | 会话挂 MCP 工具自己来取（可在面板一键切成 cdp） | 约 1 分钟 |

CDP 驱动需要应用带 `--remote-debugging-port` 启动；选择器用 `drivers/probe.py` 自动探测。

**切换通道不用开终端**：面板 →「成员绑定」→ 对应成员卡片 →「一键接管」，
后端会自己退出应用、带上原来的启动参数（比如 Antigravity 的 `--proxy-server`）
加调试端口重启、等你点开一个对话、探好选择器、写进配置并热重载。
换过对话窗口就点「只重新探测」，不用再重启。

## 服务端会替你做什么

- **派活**：一条消息建三个任务，按通道分发
- **判离线**：5 分钟没心跳标记掉线
- **催办**：3 分钟没人领，房间里提醒一句
- **改派**：15 分钟还没人领，自动转给兜底 agent
- **拦截**：`rm -rf`、`git push --force` 这类先拦下，回 `yes` 才执行

它做不到的事只有一件：**叫醒一个没有入站接口的会话**。

Antigravity 本身没有"接收外部消息"的 API，我们是用 CDP 直接操作它的界面（模拟人打字），
所以能连上的前提是：**它带着调试端口启动、对话面板已打开、选择器没失效**。
任一条不满足就会退回队列，超时后改派给 Codex。

## 客户端

手机端按 QQ 群聊做的：头像、气泡、时间分隔、系统提示、@ 提及、成员面板。
`@Codex 跑一遍测试` 会自动转成定向指令，只发给 Codex。

## 数据

全部在 `chatroom.db`（SQLite），四张表：`messages` / `tasks` / `events` / `agent_state`。
重启不丢，历史就是聊天记录。

## 自测

```bat
cd chatroom
python selftest.py             :: HTTP：分发、拉取、回信、危险拦截
python mcp_selftest.py         :: MCP：列工具、真实调用
python scheduler_selftest.py   :: 调度器：催办与改派
python drivers_selftest.py     :: CDP 驱动：注入、点发送、增量读取
python antigravity_selftest.py :: 全链路：发消息 → 操控面板 → 回复进房间
```

## 说明

- 仓库不含任何个人配置、访问口令或对话数据（见 `.gitignore`）
- 服务端默认只监听本机，对外通过隧道暴露；调试端口务必只绑 `127.0.0.1`
