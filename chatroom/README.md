# Agent Room

服务端 + 两个客户端：**手机发一句话，三个 agent 在各自会话里干活，回信进同一个房间，全部落库。**

> **这个目录是共享内核**，不是最终产品形态。
> 想装成桌面软件请用 `../server-win`（Windows）或 `../server-mac`（macOS），
> 手机用 `../android`。这里保留的是业务逻辑本体：服务、调度、会话适配、CDP 驱动、
> 面板接口、桌面控制台页面。两个 server 目录只放平台那一层，靠 `sync-core` 把这里复制过去。
> 直接在这里跑也完全能用，就是配置和数据会落在代码旁边。

- **服务端**：装 Codex / WorkBuddy / Antigravity 的那台电脑
- **手机端**：Agent Room App（安卓）。网页聊天页已经删了，`/` 只回一句「请用 App」
- **桌面控制台**：同一台电脑上的原生窗口，管配置、任务、会话绑定、自检和日志（见第五节）

## 会话怎么接进来

三家 agent 的能力不同，但对手机来说没有区别。

| Agent | 方式 | 会话在哪 | 延迟 |
|---|---|---|---|
| **Codex** | **投递**（默认）：`codex queue` 塞进桌面版那条活会话；也可退回 `codex exec` 双工 | 你开的那个会话 | 秒级 |
| **Antigravity** | **本地接口投递**（默认）：投进它自己 `language_server` 的接口，**不用重启**；也可走 CDP（要带调试端口重开） | 你正在用的那个对话 | 秒级 |
| **WorkBuddy** | **协作**（默认）：挂 MCP 自己取；也可切成 **CDP 直控** | 你开的那个会话 | 1 分钟 / 秒级 |

一句话概括：**Codex 和 Antigravity 都不走 CDP 了**——一个走 `codex queue`，
一个走它自己的本地接口，都是「投进你正在用的那条会话」，手机和桌面看到的是同一个。不用为了接管去重启任何应用。WorkBuddy 没有入站接口，只能挂 MCP 自己来取。

> 说明：CDP 这条路只能操作 Electron / Chromium 的界面。Codex 的终端 TUI
> 没有 DOM 可点（stdin 被终端占着），这种场景要用退路 `duplex`：服务端拉起
> `codex exec`、`--continue` 续上同一个 thread——上下文连续，但不在你手动开的那个窗口里。

## 一、安装服务端（Windows）

装在有三个 agent 的那台电脑上。

**前置**：Python 3.10 以上。没有就去 https://www.python.org/downloads/ 装，安装时**必须勾选** `Add python.exe to PATH`。

**然后只有一步**：双击 `install.bat`。它会自动做四件事：

1. 检查 Python 版本（低于 3.10 直接报错退出）
2. 建虚拟环境 `.venv`（不污染系统 Python）
3. 装依赖 `fastapi / uvicorn / mcp / websockets`
4. 生成 `config.json`：**随机 32 位口令**、探测空闲端口、建好 `work/` 工作目录

跑完屏幕上会打印你的访问地址，类似：

```
  端口     : 8090
  工作目录 : C:/tools/chatroom/work
  访问口令 : xQ7m...（32 位）

  电脑上打开 : http://127.0.0.1:8090/?token=xQ7m...
```

**自检**（装完或出问题时跑）：

```bat
.venv\Scripts\python.exe doctor.py
```

会逐项检查 Python、依赖、口令强度、端口占用、工作目录、Codex 命令、调试端口，缺什么直接告诉你。全部通过再启动。

**启动**：双击 `start.bat`。端口从 `config.json` 读，不用改脚本。

**开机自启**：`Win+R` → `shell:startup` → 把 `start.bat` 的快捷方式拖进去。

### macOS / Linux

同样的四件事，脚本换成本仓库的 `.sh`：

```bash
./install.sh      # 建 venv、装依赖、生成 config.json
./start.sh        # 无界面启动
./start_panel.sh  # 开原生窗口（没装 pywebview 会自动退回浏览器）

.venv/bin/python doctor.py   # 自检
```

Linux 上如果没有 `python3-venv`，先 `sudo apt install python3-venv`。

> `config.json` 里 `session_mode` 决定每个 agent 用哪种通道：Codex 走投递、
> Antigravity 走它自己的本地接口、WorkBuddy 走队列。Codex / Antigravity 的老配置里
> 写着 `cdp` 的会被自动改判成投递——cdp 要杀掉应用重开才拿得到端口，而投递在
> 现有会话上就能用。

## 二、把三个会话接进来

### Codex（和另外两个一样，走 CDP）

Codex 的对话界面也是 Chromium：带调试端口打开，服务端就能像操作 Antigravity
那样直接读写它的 DOM——同一条驱动、同一套选择器、同样的「执行中」气泡处理。

```json
"session_mode": { "codex": "cdp" },
"drivers": {
  "codex": {
    "cdp_url": "http://127.0.0.1:9224",
    "match": "codex",
    "input": "textarea",
    "send": "button[aria-label*='Send']",
    "reply": "body",
    "settle": 1.5,
    "skip_reply": "[data-placeholder='true'], .thinking"
  }
}
```

先带端口启动界面，再探一次选择器（`input` / `send` 必须按你的版本实测）：

```bat
codex --remote-debugging-port=9224
python drivers\probe.py --cdp-url http://127.0.0.1:9224 --match codex
```

面板里点「只重新探测」也是同一件事。**Codex 没有独立的 `.app`**，面板没法替它
退出重启：「一键接管」对它只会连已经开着的端口，端口不在就直接告诉你该怎么做，
不会拿空路径去杀进程。

`skip_reply` 是「执行中」占位气泡的选择器。**不填也能用**——驱动还会按
`data-placeholder` / `data-skeleton` / `data-thinking` 这类结构属性自己认；
填上你那个版本的气泡容器会更稳（文案写「执行中」还是「思考中」都不影响识别）。

### Codex（退路：命令行双工）

不想要界面那套，就切回 `duplex`，服务端自己调 `codex exec`：

```json
"session_mode": { "codex": "duplex" },
"codex_cmd": ["codex", "exec", "{prompt}"]
```

如果 `codex` 不在 PATH，写绝对路径，比如
`["C:/Users/你/AppData/Roaming/npm/codex.cmd", "exec", "{prompt}"]`。

续会话是自动的，不用配：第一条消息跑完后服务端会记住 `thread_id`（存在 `sessions_state.json`），
之后自动改写成 `codex exec resume <thread_id> --json <prompt>`。三个开关：

| 键 | 默认 | 作用 |
|---|---|---|
| `codex_resume` | `true` | 关掉就是每条消息都开新会话 |
| `codex_json` | `true` | 用 `--json` 拿事件流，进度和最终答复分开；关掉退回纯文本解析 |
| `codex_skip_git_check` | `true` | 工作目录不是 git 仓库时也允许执行；关掉后 codex 会拒绝在非仓库目录跑 |

如果 `codex exec` 需要额外参数（比如固定模型 `-m`），直接写进 `codex_cmd`：
`["codex", "exec", "-m", "gpt-6-luna", "{prompt}"]`。
要完全自定义续会话写法，另配 `codex_resume_cmd`，里面可以用 `{session}` 和 `{prompt}`。

> 两种通道二选一。`duplex` 不用开界面、没有选择器要维护，但每句话都重开一个进程，
> 中间过程看不见；`cdp` 操作的则是你眼前那个会话，过程能一路读出来。

### WorkBuddy（MCP）

WorkBuddy 的 MCP 配置在 `~/.workbuddy/mcp.json`（Windows 是 `%USERPROFILE%\.workbuddy\mcp.json`），在里面加：

```json
{
  "mcpServers": {
    "agent-room": {
      "command": "python",
      "args": ["C:\\tools\\chatroom\\mcp_server.py", "--agent", "workbuddy"]
    }
  }
}
```

Mac / Linux 上把路径换成绝对路径，例如：

```json
"args": ["/Users/你/chatroom/mcp_server.py", "--agent", "workbuddy"]
```

建议用 `.venv/bin/python` 的绝对路径当 command，避免 `python` 指到没装 `mcp` 的那个解释器。

重启 WorkBuddy，在会话里确认工具已加载（应该有 `room_pull` 等 5 个）。

### Antigravity（MCP）

在 IDE 的 MCP 设置里加同样的 server，只把 `--agent` 改成 `antigravity`：

```
command: python
args:    C:\tools\chatroom\mcp_server.py --agent antigravity
```

Mac / Linux 同理，路径换成 `/Users/你/chatroom/mcp_server.py`。

## 三、每个会话开场粘一段

在三个会话里各粘一次，之后它就知道自己的身份和节奏：

```
你是 Agent Room 的常驻成员，身份 antigravity（WorkBuddy 会话改成 workbuddy）。
房间工具：room_pull / room_say / room_status / room_done / room_who / room_upload / room_release。
生成了报告、图片、压缩包就用 `room_upload(文件路径)` 交上来，手机上能看到卡片并下载。

工作规则：
1. 每次开始前先调 room_pull()，它返回待办任务、未读消息、其他成员在做什么。
2. 有待办任务时，先 room_status("正在做什么")，再动手。
3. 中间结论和提问用 room_say()，不要憋到最后。
4. 干完调 room_done(任务号, 结果摘要)。
5. 没有待办就什么都不做，不要空转。
6. 只在当前会话里工作，不要新开会话。
7. **只交自己手上那条任务**。room_pull 发的 claim 是这条任务的凭据，交结果时
   自动带上；凭据对不上服务端直接拒收（结果不进房间）。看到任务的前提是
   room_pull 把它派给了你——没派给你就没有凭据，也就交不上去。
8. **看到「本会话现在不接活」就停**。那说明同一身份正被另一个窗口的会话占着，
   不是「今天没事」。别领任务、别交结果（交也会被拒），等那边收工再 pull。
   要立刻换窗口干，就在旧窗口调一次 room_release()。
```

> 为什么有 claim：2026-12-08 出现过一次真实的串会话——同一台机器开着两个
> WorkBuddy 会话，一个在解压压缩包，一个在改发版流水线。房间当时只按人分派任务，
> 结果「以后发版要三段齐发」收到的是「解压完成，代码已经放到 ProjectSpace」。
> 现在领任务时发一次性凭据，交结果必须原样带回，并且一条任务同一时刻只归一个会话。

> 为什么还要租约（2.6.38）：claim 只能证明「这条任务是你领的」，证明不了
> 「这条任务该由你领」。两个会话同时开着，谁先 pull 谁就领走了别人的活，交上来完全
> 合法。所以一个身份同一时刻只放一个活跃会话进来：手上有活的一直占着（不看时间），
> 空闲的 4 分钟（`scheduler.lease_ttl`）后让位；交付完立刻让位。

WorkBuddy 那边如果不想手动，就用**每分钟**的自动化反复执行这段（它的上下文会从 `room_pull` 重建，不依赖记忆）。

## 四、手机

```bat
tailscale funnel --bg 8090
```

拿到 `https://你的机器.xxx.ts.net`（或直接用 tailnet 的 `100.x` 地址），在 App 的「设置 → 服务器」里填地址和口令即可。

## 五、桌面控制台（在服务端本机）

手机端是"发指令"，桌面端是"管这台机器"。双击 **`start_panel.bat`** 开一个原生窗口，里面是六个页签：

| 页签 | 能干什么 |
|---|---|
| **概览** | 运行状态、端口、运行时长、数据库大小、三个成员在干什么、本机/手机访问地址（一键复制） |
| **任务** | 按状态筛任务；被拦截的指令直接点「批准」；失败的重跑；卡住的改派给 Codex 或取消 |
| **会话绑定** | 每个成员绑哪个会话（Codex 填 thread id、Antigravity 填标题校验、WorkBuddy 填显示名），切换 duplex / cooperative / cdp 通道 |
| **配置** | 端口、工作目录、`codex_cmd`、超时、自动分发成员、调度器阈值；另有原始 JSON 兜底 |
| **自检** | 和 `doctor.py` 同一套检查，结果直接列在界面上；探测调试端口、扫描并写入驱动配置 |
| **日志** | 事件流（谁在什么时候干了什么）+ 服务端运行日志 |

**保存即生效**：除端口外都不需要重启——保存时把配置灌进运行中的进程，重建会话适配器、重载调度器阈值。

**为什么面板要单独一道门**：面板能改 `config.json`，而里面的 `codex_cmd` 就是一条要执行的命令，改它等于能在这台机器上跑任意命令。所以 `/api/panel/*` 比手机端严一档，必须**同时**满足：

1. 请求来自 loopback（`127.0.0.1` / `::1`）——隧道捅到公网后，手机走的是 `100.x`，进不了这些接口
2. token 正确

所以面板**只能在服务端那台电脑上打开**，从手机访问会被挡成一张说明页。这不是 bug，是设计。

### 装不装 pywebview 都行

```bat
python desktop.py            :: 原生窗口（需要 pywebview）
python desktop.py --browser  :: 强制用浏览器
python start.bat             :: 只要服务，不要窗口
```

`start_panel.bat` 第一次会尝试 `pip install -r requirements-desktop.txt`；装不上就退回默认浏览器打开 `/panel`，功能完全一样，只是多个地址栏。窗口关掉时，它自己起的服务也会跟着停；如果端口上已经有服务（先跑了 `start.bat`），它会直接复用，不会起第二个。

> 面板是 `client/panel.html`，服务端在 `/panel` 提供；数据接口在 `panel_api.py`。两者都不影响手机端。

## 目录

```
chatroom/
  install.bat        一键安装（建 .venv、装依赖、生成配置）
  start.bat          启动服务（端口从 config.json 读）
  start_panel.bat    启动桌面控制台（服务 + 原生窗口）
  desktop.py         桌面面板启动器（pywebview，缺依赖退回浏览器）
  panel_api.py       面板数据接口（只认本机来源）
  init_config.py     生成 config.json：随机口令 + 探测端口
  doctor.py          环境自检
  server.py          服务端：页面 + WebSocket + 分发
  sessions.py        会话适配器：DuplexSession / CooperativeSession
  mcp_server.py      MCP 工具，给 WorkBuddy / Antigravity 挂
  agent_client.py    命令行备用（没 MCP 时用它）
  db.py              SQLite
  client/
    panel.html       桌面控制台
    icon.svg
  requirements-desktop.txt  桌面窗口依赖（可选）
  selftest.py        HTTP 端到端自测
  mcp_selftest.py    MCP 通道自测
  claim_selftest.py  任务凭据自测（一条任务只归一个会话）
  lease_selftest.py  会话租约自测（一个身份只放一个活跃会话）
  panel_selftest.py  桌面面板自测（权限、配置、绑定、任务）
```

## 会话绑定：入群的是某个会话，不是整个应用

一个应用里可能开着五个对话，只有其中一个该进群。所以群成员的身份是**会话**，不是应用。

```json
"sessions": {
  "codex":       { "id": "th_abc123", "label": "重构 data 管线" },
  "antigravity": { "expect_title": "重构 data 管线", "title": "h1", "label": "重构 data 管线" },
  "workbuddy":   { "label": "论文配图" }
}
```

三家能做到的程度不一样：

| Agent | 能否精确指定会话 | 做法 |
|---|---|---|
| **Codex** | ✅ 能 | `codex_cmd` 里放 `{session}` 占位符，会替换成 `sessions.codex.id`，上下文接到那个 thread |
| **Antigravity** | ⚠️ 只能锁定"当前打开的那个" | 用 `expect_title` 校验标题，不符就中止，避免打错会话 |
| **WorkBuddy** | ✅ 天然就是 | 只在目标会话里粘开场提示词，那个会话才会去 `room_pull` |

### Codex：按 thread id 绑定

```json
"codex_cmd": ["codex", "exec", "--session", "{session}", "{prompt}"]
```

`{session}` 会被替换成 `sessions.codex.id`；没填 id 时该参数自动去掉，不会留空。

### Antigravity：按会话 id 绑定（默认，不用重启）

它自己的 `language_server` 会在本地开一个 agent 接口，端口和 CSRF 写在
`~/.gemini/antigravity/daemon/hub_<pid>.json`（**每次启动都变，所以别手填**）。
服务端读这个文件拿地址，然后：

- `SendUserCascadeMessage` 把话投进 `sessions.antigravity.id` 指的那条会话；
- `GetCascadeTrajectorySteps` 读回 `plannerResponse.response`；
- `ListConversations` 拿标题和「在跑 / 闲着」，面板的下拉就是这么来的。

前提只有一条：**桌面版开着**。不用 `--remote-debugging-port`，不用杀掉重开，
所以用启动器/中文补丁那套环境拉起来的实例也能直接用。

面板里是一步到位：成员卡 → 下拉选会话 → 「一键接管（不重启）」。

如果非要走 CDP（要截图、要点按钮那种），才需要带调试端口重开，并用
`expect_title` 校验标题——但日常派活没必要。

### WorkBuddy：靠提示词界定

MCP 工具是应用级的，但只有粘了规则的会话会主动轮询。换会话就重新粘一次，等于"换人入群"。

## 服务端就是自动化层

它替你做四件事，但**不能替一个没有入口的会话"醒过来"**。这两者必须分开：

| 能自动做 | 做不到 |
|---|---|
| 派活、重试、判离线 | 叫醒 Antigravity（没有入站接口） |
| 超时催办（写进房间） | 强制 WorkBuddy 立刻执行（只能等它轮询） |
| 超时改派给别的 agent | 接管你手动打开的 Codex 终端窗口 |
| 汇总状态、记录事件 | 在 IDE 里替你点按钮 |

调度器配置：

```json
"scheduler": {
  "enabled": true,
  "tick": 10,             // 每 10 秒扫一次
  "nudge_after": 180,     // 3 分钟没人领 → 房间里催一句
  "reassign_after": 900,  // 15 分钟还没人领 → 改派
  "offline_after": 300,   // 5 分钟没心跳 → 标离线
  "fallback": "codex"     // 改派给谁
}
```

**改派才是解决"Antigravity 不会自己醒"的正解**：不是想办法叫醒它，而是不让任务卡在它身上。它不来，15 分钟后 Codex 接手，你在手机上照样拿到结果。

## 操控 IDE 类应用（CDP 驱动）

> **Antigravity 用不着这一节**：它有自己的本地接口，开着就能投（见上面「按会话 id 绑定」）。
> CDP 只留给 WorkBuddy，以及「必须截图/点按钮」的特殊场景。

三条路，按稳定性排：

| 方式 | 原理 | 稳定性 | 前提 |
|---|---|---|---|
| **CDP 注入**（已实现） | 开调试端口，直接读写 IDE 的 DOM | 中，选择器改版要跟着改 | 启动参数 |
| GUI 自动化 | 截图 + 点坐标 + 打字 | 低，窗口被遮挡/改分辨率就废 | 窗口必须在前台 |
| 写扩展 | 扩展监听本地端口再注入 | 高 | IDE 允许装第三方扩展 |

### 开启调试端口

```bat
antigravity.exe --remote-debugging-port=9222
```

验证：

```bat
curl http://127.0.0.1:9222/json
```

能看到页面列表就说明通了。

### 一条命令搞定配置

带参数重启应用后，跑：

```bat
python drivers\autodiscover.py --write
```

它会扫 9222–9226，认出哪个端口是哪个应用（按窗口标题），自动提取输入框 / 发送按钮 / 回复区的选择器，写进 `config.json` 并把该 agent 切成 `cdp` 模式。重启服务端生效。

只想知道扫到了什么、先不写：

```bat
python drivers\autodiscover.py
```

### 手动配置（自动发现失败时）

```json
"session_mode": { "antigravity": "cdp" },
"drivers": {
  "antigravity": {
    "cdp_url": "http://127.0.0.1:9222",
    "match": "antigravity",
    "input": "textarea",
    "send": "button[aria-label*='Send']",
    "reply": "[data-testid='chat-log']",
    "settle": 1.5,
    "timeout": 180
  }
}
```

- `input` / `send` / `reply` 是 CSS 选择器，**必须按你的版本改**
- 找法：IDE 里按 F12 打开 DevTools → 点输入框 → 右键 Copy selector
- `settle` 是"回复文字停止变化多久算说完"，流式输出时调大一点

### 连不上会怎样

服务端会写一条系统消息说明原因，任务**退回队列**，等 Antigravity 自己 `room_pull` 来取。不会卡死，也不会静默失败。

### WorkBuddy 也走这条路

它同样是 Electron，同一个驱动就能用。三步：

**1. 带调试端口重启 WorkBuddy**

```bat
"C://TSL//Applications//WorkBuddyAI//WorkBuddyAI.exe" --remote-debugging-port=9223
```

（路径按你的实际安装位置改。）

**2. 跑探测器，让它自己找选择器**

```bat
python drivers\probe.py --cdp-url http://127.0.0.1:9223 --match workbuddy
python drivers\probe.py --cdp-url http://127.0.0.1:9223 --match workbuddy --json
```

第一条给你看页面上有哪些输入框、按钮、消息区；第二条直接输出能粘贴的配置草案。

**3. 填进 config.json，把模式改掉**

```json
"session_mode": { "workbuddy": "cdp" },
"drivers": {
  "workbuddy": {
    "cdp_url": "http://127.0.0.1:9223",
    "input": "#chat-input",
    "send": "button[aria-label='发送']",
    "reply": "body",
    "settle": 2.0
  }
}
```

`reply` 先留 `body`（整页差分），跑一次看看读出来干不干净，脏的话再用 F12 换成具体消息容器。

> 默认仍是 `cooperative`，因为选择器得按你的版本实测。填好并验证通过后再改成 `cdp`；万一端口没开，服务端会自动退回队列，不会卡死。

### 风险

1. **调试端口等于完全控制那个应用**。只绑 `127.0.0.1`，别开在 `0.0.0.0`。
2. **选择器会随版本失效**。升级后如果报"找不到输入框"，跑一次 `probe.py` 重新填。
3. **不是所有 Electron 构建都允许 `--remote-debugging-port`**。如果参数被忽略（`curl` 连不上），退回 GUI 自动化（慢且脆）。

## 客户端：QQ 群聊形态

手机端就是按 QQ 群聊做的，因为它的结构天然对得上：**你是群主，三个 agent 是群成员**。

| QQ 的部件 | 这里的对应 |
|---|---|
| 群名 + 人数 + 在线数 | Agent Room · 4 人 · 3 在线 |
| 群公告 | 谁正在工作（实时刷新） |
| 头像 + 昵称 + 气泡 | 每个 agent 一个颜色，气泡带小尾巴 |
| 自己的蓝色气泡（右对齐） | 你说的话 |
| 居中灰色时间 | 超过 5 分钟自动插入一条 |
| 居中系统提示 | 拦截、催办、改派 |
| @ 提及 | 弹成员列表，选完自动转成 `/c` `/w` `/a` |
| 群成员面板 | 右上角 ☰，看每个人在干什么 |
| "以下是新消息"分隔线 | 你翻历史时来了新消息 |
| 右下角"有新消息"浮标 | 点一下回到底部 |

输入逻辑跟 QQ 一样：**Enter 发送，Shift+Enter 换行**。底部还有 `/c` `/w` `/a` 快捷键。

### @ 就是定向派活

输入 `@Codex 跑一遍测试`，客户端会转成 `/c 跑一遍测试`，只发给 Codex。

## 指令

**发言和派活是两回事**：不带斜杠的消息只在房间里聊天，不会让任何 agent 执行命令。
想让谁干活就明确写出来，没有「发给全体」这回事。

| 你发 | 结果 |
|---|---|
| `大家早，今天聊两句` | 只进房间，不建任务 |
| `/c ...` `/w ...` `/a ...` | 只派给对应的那一个 agent |
| `yes` | 批准最近被拦截的危险指令，仍交给原目标 |

危险指令拦截只对显式派活生效：普通发言里提到 `rm -rf` 不会被拦，因为它根本不会执行。

同一个 agent 同时只跑一条：模拟点击的通道（codex / CDP 直控）共用输入框和调试连接，
第二条会排队等第一条跑完，房间里有「正在忙，已排队」提示。协作式的成员不在此列。

## 数据

`chatroom.db`：`messages` / `tasks` / `events` / `agent_state`。重启不丢。

## 已知限制

1. **Antigravity 不会自己醒**。它没有后台进程，只有你在会话里说话（或调 `room_pull`）时才动。调度器能做的只是催办和改派。
2. **WorkBuddy 有 1 分钟级延迟**，取决于自动化周期。
3. **没有系统推送**。安卓端能收到「任务结束」通知，但靠的是 App 自己那条 WebSocket
   + 前台服务，不是 FCM——服务端在家里电脑上，没有 Google 的推送通道。所以：
   App 在后台（或锁屏）能提醒，**进程被划掉之后就收不到**。要真正的离线推送，
   得接企业微信/钉钉的 webhook，`wecom-bridge/` 里有现成的。
4. **公网暴露 = 公网可执行**。token 必须够长，别用弱口令。
5. **改派会丢上下文**。任务从 Antigravity 改派给 Codex 时，Codex 拿到的只有任务描述，看不到 Antigravity 那边的中间过程。所以关键任务别指望改派。

## 自测

```bat
python selftest.py            :: HTTP：分发、回信、改派防护、长消息、历史分页、产物与缩略图
python mcp_selftest.py        :: MCP：列工具、真实调用 pull/say/status/who
python scheduler_selftest.py  :: 调度器：催办、超时改派、领走不回音判负
python claim_selftest.py      :: 任务凭据：两个会话抢同一条、凭据不对拒收、闲置退回
python lease_selftest.py      :: 会话租约：第二个会话被挡住、手上有活不让位、交付即让位
python drivers_selftest.py    :: CDP 驱动：注入、点发送、增量读回复
python antigravity_selftest.py:: 全链路：发消息 → 操控面板 → 回复进房间
python binding_selftest.py    :: 会话绑定：Codex 带 id、CDP 标题校验
python panel_selftest.py      :: 桌面面板：权限隔离、配置读写、绑定、任务
python drivers/probe.py --cdp-url http://127.0.0.1:9223 --json   :: 探测选择器
```
