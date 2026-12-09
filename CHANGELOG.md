# Changelog

这个项目遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。
版本号唯一来源是仓库根目录的 `VERSION`，发版时打 `vX.Y.Z` 标签，
安装包挂在对应的 GitHub Release 上。

## [2.6.45] - 2026-12-09

### Removed

- **codex 的「能不能双向」判定整段删掉。** 那是个 `codex app-server --help`
  探测：只证明「有这个词」，不证明它跑得起来；更糟的是判不通时静默退回投递——
  一条答不了审批的通道。「一键接管」于是会在少了一半功能的情况下显示成功，
  用户要等到第一次被卡住才发现手机上没卡片。现在 `sessions.mode_of` 对 codex
  恒返回 `app-server`，不再有分支；`AGENTROOM_CODEX_CHANNEL` 只留给自测/诊断。

### Changed

- **接管改为「真起一次」。** `codex_app_server.available/_probe` →
  `async verify(cfg)`：起真进程、发 `initialize`、拿到回包才算通过。接管时
  失败直接 400 并说明「先升级 ChatGPT / codex-cli」，**配置一个字都不写**。
- `codex_live_selftest` 同步改用 `verify`。

### Fixed

- `MODES_ALLOWED` 漏了 `app-server`：面板上把 codex 通道选成双向会被
  `/api/sessions` 回 400。2.6.44 加了这个选项，校验表却没跟上。
- 删掉随投递一起作废的 `_daemon_up` / `_daemon_probe` 与相关面板文案。

### Added

- `codex_takeover_selftest` 新增一条：app-server 起不来时接管必须当场拒绝、
  配置原样不动（用 `/bin/false` 当 codex，握手必然失败）。原「投递分支」
  的断言全部改成双向。

## [2.6.44] - 2026-12-09

### Changed

- **「一键接管」之后不用再动任何开关，而且接管完就能在手机上答审批。**
  以前接管把 codex 写成「投递」（`queue`）：消息进得去、答案出不来，所以它
  停下来问「这条命令放行吗」时，服务端只能等到超时，手机上根本没有可点的卡片。
  审批只存在于双向通道（`app-server`），而那条通道以前要人手去 config 里写
  `session_mode.codex = "app-server"`——把机器能力问题变成了人的记忆负担。
  现在接管会自己判一句「这台 codex 认不认 app-server」：认就写双向，不认才写
  投递，并当场说明「能派活，但需要审批时手机上答不了」。不需要任何后续操作。
- `sessions.mode_of` 对 codex 也改成同一套判定：能双向就双向，不再要求配置里
  显式写了才走。`AGENTROOM_CODEX_CHANNEL=queue|app-server` 可强制指定（自测用）。
  探不到原因记在 `sessions.CODEX_FALLBACK_WHY`，概览直接显示，省得人猜
  「为什么没有选择题」。
- `turn/start` 现在显式下发 `approvalPolicy`（`require_approval=true` → `on-request`）。
  不靠用户机器上 `config.toml` 的默认值——那个可能是 `never`，于是它永远不问，
  审批功能看起来就是坏的。
- 概览的 Codex 卡片按**实际走的通道**渲染（双向时显示「双向通道」而不是
  「队列 0 条 · 写锁：空闲」），面板标题从「Codex 投递」改成「Codex 通道」。

### Fixed

- **绑定的会话已经没轨迹时，第一次派活直接报错。** `thread/resume` 除了
  `already has an active writer`，还会回 `no rollout found`（会话被删 / 换机器 /
  刚建没跑过）。以前只放过前一种，后一种会把错误原样抛给用户；现在两种都退回
  「房间自己开一条」，并在气泡里说清是哪一种。

### Added

- `chatroom/codex_live_selftest.py`：**真 codex** 的审批往返（派活 → 它要点头 →
  我们答「允许一次」→ 它执行 → 回正文）。假 codex 只能证明我们认得自己编的协议，
  这一条证明真协议也认得。要联网、要花额度，所以不在默认自测集合里。
- `chatroom/run_all_selftests.py`：一条命令跑完所有自测并汇总。
- `antigravity_selftest` 不再偶发红：派活前先等 chrome 的调试端口真的起来
  （只等服务端 `/health` 不够，冷启动那两秒会让消息落到没就绪的端口上）。

## [2.6.43] - 2026-12-09

### Added

- **Antigravity 也会问了。** 以前 hub 通道只认 `PLANNER_RESPONSE`，它一旦停下来
  等你回答，服务端就一路等到 timeout，手机上只看到「执行中」然后半截话。
  真实的等待态是轨迹里一条 `CORTEX_STEP_TYPE_ASK_QUESTION` + `STATUS_WAITING`，
  答案要用 `HandleCascadeUserInteraction`（轨迹 id + 步序号 + `askQuestion`）
  回写。现在单选题、多选、自定义补充、跳过、以及一次问好几件事都接住了；
  「要动命令/写盘」的 permission 与 runCommand 确认也会弹到手机上。
- 新增 `chatroom/ask_hub_selftest.py`：假 hub 跑真的 `AntigravityHubSession`，
  单选 / 多选+自定义 / 跳过 / 多问 / 审批五条路各走一遍。

### Fixed

- **Codex 的审批以前是替人拒绝的。** `_handle_approval` 没有 UI 时直接回 `"decline"`，
  而且回的是裸字符串——按 `CommandExecutionRequestApprovalResponse` 的 schema，
  应答必须是 `{"decision": …}`，形状根本对不上。现在弹「允许一次 / 本会话都允许 /
  拒绝 / 中断」，回 `accept` / `acceptForSession` / `decline` / `cancel`；
  `item/fileChange/requestApproval` 一并接住。
- **Codex 的正文以前永远是「(无输出)」。** app-server 的 item 类型是 camelCase
  （`agentMessage` / `commandExecution`…），代码按 snake_case 匹配，一条都命中不了。
  统一在收口处改名，顺带把「只有报错没有正文」判成失败——以前会当成成功返回。
- `turn/start` 现在显式带 `model`：不传就用全局默认，本机实测直接
  404 `Model "gpt-image-2" is not supported`，而 `codex exec` 那条路是用 `-m` 指定的。
- **绑定线程被 Codex 桌面版占着时不再卡死。** app-server 只允许一个写者，
  桌面版开着那条会话就回 `already has an active writer`；带历史 fork 要重灌整条
  轨迹（实测 >280 秒没回）。现在改为开一条「房间自己的」线程并把 id 记进
  `sessions_state.json`，下一轮接着用；消息里会明说这件事，免得人在桌面上
  找不到自己刚派的那句话。

### Notes

- `session_mode.codex` 设成 `app-server` 才能答题（`queue` 是单向投递）。
  桌面版占着原会话时，房间的 codex 活会落在它自己那条线程里；想共用一条，
  把桌面版里那条会话关掉再发。

## [2.6.42] - 2026-12-09

### Fixed

- **安卓的选择题 / 审批面板其实一直没渲染出来**（2.6.40、2.6.41 都是）。
  `activity_main.xml` 里的 `<include android:id="@+id/askPanel" …>` 会把被包含
  布局**根节点**的 id 覆盖掉（`LayoutInflater.parseInclude` 里就是 `setId`），
  于是 `ask_panel.xml` 根上的 `askPanelRoot` 在视图树里根本不存在，
  `AskPanel` 按它 `findViewById` 拿到 null——APK 能编、能装、能启动，
  agent 一提问就崩，面板永远不出现。去掉这个多余的 id 即可（代码里从没引用过
  `R.id.askPanel`）。
- 新增 `android/check_ui.py`：不用 SDK、几秒钟的界面静态自检——`<include>`
  覆盖根 id、Kotlin 里 `R.id / R.string / R.color / R.drawable / R.layout`
  是否真实存在、所有 XML 是否合法。已接进 CI 的安卓作业，排在编包之前，
  这类「编得过但跑起来是空的」不再能发出去。

### Notes

- 想让 codex 真的弹出选择题，`session_mode.codex` 要设成 `app-server`
  （`queue` 是单向投递，问不了）；危险指令的「允许 / 拒绝」由权限模式决定，
  默认 `supervised` 就会拦。

## [2.6.41] - 2026-12-09

### Added

- **Codex 的选择题终于能答了**（新通道 `app-server`）。Codex 的
  `request_user_input` 一直以结构化事件形式存在（`questions[].options[]` 带
  label/description），但 `codex exec` 是单向的、`codex queue` 投递答不了题、
  桌面版又不给 CDP。现在服务端直接起 `codex app-server` 走双向 JSON-RPC：
  收到 `item/tool/requestUserInput` 就转成手机上的选择题面板，答完用
  `{answers: {<question id>: {answers: [...]}}}` 回写，agent 继续跑。
  配置 `session_mode.codex = "app-server"` 启用；不配仍是原来的投递通道。
- 新增 `chatroom/codex_app_server.py`（stdio JSON-RPC 客户端）与
  `app_server_selftest.py`（假 app-server 验证握手 → 投任务 → 收选择题 →
  回答案 → 收正文全链路）。

## [2.6.40] - 2026-12-09

### Changed

- **选择题弹层改成 t3code 风格**（安卓 + 控制台）。不再是气泡里的小入口 + 模态弹层，
  改为跟输入区一体的底部面板：收起是一条「等待你的选择」胶囊，展开是卡片，
  全宽圆角选项块、主色选中态、提交/跳过按钮；重连后能恢复未答的题。
  控制台任务页顶部也补了同样的面板，支持 `1-9` 快捷键。
- **选择题协议扩展**：`meta` 增加 `details`（选项描述/preview）、`multiSelect`、
  `allowCustomAnswer`、`dismissible`；`/api/answer` 在老格式 `choice` 之外
  支持 `choices`（多选）、`custom`（自定义答案）、`dismiss`（跳过）。
  CDP 驱动相应支持逐项点选、填自定义答案、点取消；老客户端和老驱动照常工作。

## [2.6.39] - 2026-12-09

### Added

- **每个 turn 一个检查点，一键回滚**（参考 t3code 的 checkpointing）。服务端的
  git 工作副本在任务开始前/结束后各打一个隐藏引用快照（`refs/agentroom/checkpoints`），
  不污染 `git log`、不动用户暂存区；快照含未跟踪文件。控制台任务页「看改动」、
  手机长按消息「看这一轮改了什么」都能看逐行 diff 并确认回滚。
- **权限模式**：Supervised / Auto-accept edits / Auto / Full access 四档，按 agent
  配置；危险指令不再只有「回复 yes」，而是发一条带「允许 / 拒绝」的审批消息，
  两端都能批。`git push` 在 Full access 下也每次都问（本地 hook 每次可能不同）。
- **Driver / Adapter 双注册表**：配置（哪个 agent 用哪种接法）和活实例（真正跑着的
  adapter）分开管，上层只按 agent id 路由；新增接法只需注册一个 driver，
  重载配置时 adapter 按新驱动重建。

### Fixed

- `drivers/rollout.py` 在 Windows 上缺 `fcntl` 直接导入失败，加了退化处理。

## [2.6.38] - 2026-12-08

### Fixed

- **串会话的另一半：一个身份只允许一个活跃会话。** 2.6.37 的 claim 拦住的是
  「结果交到别人任务上」，拦不住「这条活本来就不该由你来领」——凭据是它自己领的，
  交上来完全合法。现在 `pull` 之前先拿**会话租约**（`agent_state.lease_session`）：
  - 判活两条依据：手上握着 `running` 任务的会话**不看时间**（它就是在干活），
    空闲的按 `scheduler.lease_ttl`（默认 4 分钟）过期；
  - 被挡住时返回 `busy: true` 和占用者（会话标识、在忙什么、`holder.working`），
    **一条未读都不给**——两个会话共用一个游标，谁拉过一次对方就永远看不到那些消息；
  - `say` / `status` / `done` 顺手续租（只续自己的）；交付完 `done` 立刻让出租约，
    所以「换窗口接着干」不用等 TTL；
  - 新增 `POST /api/agents/{aid}/release`、`agent_client.py release`、MCP 的
    `room_release`：明确收工时主动让出，另一个会话立刻能接手。只能让出自己的，
    别人让不动（`released: false`）。
  - 老客户端（不带 `session`）统一算作一个 `~` 会话：照样能说完手里那条活，但会被
    正在干活的新会话挡住，不能反过来把人家踢掉。

### Changed

- `pull` 的返回多两处：`lease`（拿到的会话与 TTL）、以及 busy 时的 `holder` / `hint`；
  `agent_client.format_pull` 遇到 busy 直接输出「本会话现在不接活」，不再是容易
  被误读成「今天没事」的「(无)」。

## [2.6.37] - 2026-12-08

### Fixed

- **会话串了：一个会话把别的活的结论交到了别人的任务上。** 房间以前只按「人」分派
  任务（`assignee=workbuddy`），同一台机器上开着两个 WorkBuddy 会话时，任何一个
  `room_pull` 都能把活领走，干完再把手上那份结论交回来——于是「以后发版要三段齐发」
  那条任务收到的是另一个会话「解压 project_work」的结果。现在：
  - `room_pull` 领任务时发一次性**凭据 claim**（`db.claim_task`，用
    `UPDATE … WHERE status='queued'` 的 rowcount 判胜负，只有一个会话能领到）；
  - `say` / `done` / `status` 必须带 claim，服务端拿它核对「这条任务现在归不归你」，
    对不上返回 409 且**什么都不写**（房间里不留答非所问的消息）；
  - 一次只领一条：手上已有 running 任务的会话再 pull，只会把原来那条还给它；
  - 凭据闲置 15 分钟（`scheduler.claim_idle`）没动静 → 任务退回队列，
    退回时凭据写成墓碑，旧会话手里那张过期凭据不会「复活」。

### Changed

- **`room_done` 必须带任务**：以前不带 `task_id` 也能交一句话，那正是串会话的通道
  ——另一个会话随手一句结论会以这个 agent 的名义进房间，看起来像是对上一条问题的
  回答。现在没有手上任务就返回 409，让它去 `room_say` 说旁白。
- `agent_client.py` 增加 `--claim` / `--session`，`pull` 的输出里直接打印 claim
  （模型照抄即可，不用猜）。
- MCP 服务进程启动时生成会话标识（`ROOM_SESSION` 可覆盖），`room_pull` 领到的凭据
  缓存在进程内，`room_say` / `room_done` / `room_status` 自动带上——
  会话里的调用方式不变。
- 调度器的「领走后没回音判负」带上了任务当前凭据（内部接管，不该被 claim 闸住）。

### Note

- **服务端和 MCP 必须同版本**：这两个都从同一个 app 包里出。装 2.6.37 之前，
  旧包里的 MCP 不带 claim，对新服务端的 `say` / `done` 会被拒（409）。

## [2.6.36] - 2026-12-08

### Removed

- **网页聊天页删除**：`client/index.html`（手机浏览器聊天页）、`md.js`、`md_test.js`、
  `manifest.json` 移除，`ui_selftest.py` 一并删掉。这个服务的场景是「人不在家、只拿手机」，
  手机上有 App 就够了，再养一份网页聊天界面就要同步维护两套 markdown 渲染和折叠逻辑。
  `/` 现在只回一句「请用 App」；`/api/*`、`/ws`、`/api/panel/*` 都还在。

### Kept

- **桌面控制台 `/panel` 保留**：`client/panel.html` 和 `icon.svg` 留着，`ui_selftest.py` 之外
  的 `panel_selftest.py`（9 项）照旧跑。它是在这台电脑上排查状态用的
  （概览 / 配置 / 自检 / 日志），跟手机端不是一回事。只是面板底部原来那个
  「打开手机版 →」的链接去掉了，改成一句「手机端用 App」。

### Changed

- **安卓界面按 t3code 重做**（`pingdotgg/t3code` 的聊天区，取的是它组件里的真实 token）：
  - 去掉头像和气泡。自己发的改成右对齐一块 16dp 圆角的浅灰，agent 说的话没有气泡，
    整宽铺开、正文 14.5sp / 行高 1.6——一条消息经常是几百字带代码块，
    套气泡只是白占左右各 12dp。
  - accent 从 `#0A84FF` 换成 indigo `#4F46E5`，并且只留给真正要点的东西
    （发送键、链接、运行中）；消息本身不再抢颜色。
  - 画布 `#FAFAFA`、卡片白、分隔线 `#E4E4E7`、次要文字 `#71717A`。
- **跟随系统深色模式**：新增 `values-night/`，画布纯黑、抬起来的面近黑，
  靠 8% 白描边分层。主题从 `Light` 改成 `DayNight`，状态栏图标跟着反色。
  markdown 里的代码块、表格、链接颜色一并换成资源引用，不再写死。

### Added

- **过程步骤按 t3code 的 work log 重做**（安卓）：默认折成一行摘要
  「12 步 · 3 条命令 · 5 个文件 · 1 次失败」，失败单独计数标红；点开展开逐条，
  再点某一条才出它的输出——三级展开，步骤多的时候不再把一条消息撑成三屏。
- **步骤行改成 26dp 细行**：20dp 图标槽（`❯` 命令 / `▤` 读文件 / `◎` 搜索 / `✎` 改文件），
  文字次要色，右侧写着 `运行中` / `N 失败` / `展开`。不套卡片——一屏里
  「消息块 + 步骤卡 + 代码块」三种边框互相打架，细行反而更清楚。
- **步骤标签人话化**：`bash -lc "pytest -q"` → `运行 pytest`；`cat a/b/c.ts` → `读取 c.ts`；
  `rg -n TODO src` → `搜索 TODO`；改文件 → `修改 server.py +2`。认不出来的老实说「运行」。
- 步骤展开的输出体缩进到图标槽之后，左边一条发丝线当引线，等宽 11.5sp，不再套灰底。
- 产物卡片去掉头像，改成和正文同一条左基线的卡片（卡片底 + 发丝线 + 15dp 圆角）。
- 时间分隔去掉胶囊底，改成纯灰细字（t3code 没有那层边框）。
- 顶栏副标题在有 agent 干活时显示「codex 执行中 · N 人 · N 在线」，并染成品牌色。

## [2.6.35] - 2026-12-08

### Changed

- **聊天界面整体重做**：品牌蓝降到 `#0A84FF`，自己气泡改渐变，气泡圆角 18dp、贴头像角 6dp；
  对方气泡加 1px 描边；聊天背景 `#F5F6F8`，正文 15.5sp。
- **连续消息合并**：同一发送者 3 分钟内的消息算一组，只显示一次头像和名字；组内间距收紧、
  组间留白，气泡圆角按首/中/末变化。名字改用发送者主题色。
- **时间分隔改小胶囊**，不再是一行灰字。
- **流式光标**：输出末尾挂闪烁光标，静默半秒熄灭；执行中改成三个点逐个亮。
- **回到底部**：不在底部时浮出「↓ N 条新消息」，点击回到底部。
- **发送中状态**：本地待发送气泡压暗，表示还没拿到服务端回执。

### Added

- Markdown 支持表格（横向滚动、表头底色）、可点击链接、代码块复制按钮与语言标签、
  分割线、任务列表 `- [x]`。
- 折叠时长代码块显示「代码块（N 行）· 展开查看」，不再把代码截成半截。

## [2.6.34] - 2026-12-07

### Changed

- **快捷指令常显**：`/c`、`/w`、`/a` 三个 agent 前缀不再藏在「+」后面，输入框上方直接点，
  点一下只把前缀塞进输入框，发之前还能改。
- **「+」改成扩展位**：和微信一样点开底部面板，先放「上传文件（即将支持）」，
  后续接拍照、文件等。
- **移除「同意上一条」**：快捷行不再保留这一项。

## [2.6.33] - 2026-12-06

### Added

- **Antigravity 也能「不重启」接管了**。以前只剩 CDP 一条路：要杀进程、带
  `--remote-debugging-port` 重开才能拿到端口——用启动器/中文补丁那套环境拉起来的
  Antigravity 一重开就得重来一遍，等于没法用。现在换成投递给它自己的本地接口：
  Antigravity 的 `language_server` 会在本地开一个 HTTP（端口和 CSRF 写在
  `~/.gemini/antigravity/daemon/hub_<pid>.json`，每次启动都变），服务端直接
  `SendUserCascadeMessage` 把话塞进正在用的那条会话，再用
  `GetCascadeTrajectorySteps` 把回复读回来。同一条会话、桌面版里看得见，
  全程不碰它的进程。
  - 成员卡里是一条下拉 + 一个按钮：打开面板就把「现在开着的对话」列出来，
    选完点「一键接管（不重启）」，写配置即可派活。
  - 配置里残留 `antigravity: cdp` 的，自动按 `hub` 派活并在界面上这么显示——
    cdp 那条路本来就要重开，留着只会让人以为「配好了但不通」。
  - 应用没开时说人话：「把桌面版打开（不用加任何启动参数）」，不是一个转不动的圈。

### Changed

- Antigravity 可选的通道变成「接口 / 协作 / CDP」，默认兜底走接口；绑过的会话被删掉时
  接管会当场改选最近一条，不会把不存在的 id 写进配置。
- 概览在通道是接口但没填显示名时，补成「Antigravity · 本地接口」，不再显示「未绑定会话」。
- `doctor.py` 增加 Antigravity 接口与会话检查（是否需要重启、会话还在不在）。

### Fixed

- **MCP 的 `room_who` 永远返回「(空)」**。它读的是 `/api/health`，而那个接口为了
  被本机反复探活已经瘦身成只回 `{"ok":true}`（没有 agents）。改读 `/api/state`。
- `mcp_selftest.py` 的工具清单漏了 `room_upload`（早就加了），一跑就红。

## [2.6.32] - 2026-12-06

### Changed

- **「等你选择」的选项改成下方弹层**（网页 + 安卓）。气泡里只留一个「选择（N 项）」
  入口，点开从底部升起一条选项列表，整行可点、带蒙层、可取消。以前选项直接摊在气泡里：
  五六项就把气泡撑成一面墙，长选项在窄气泡里还会被挤成两三行——而这一步 agent 是
  停住等着的，越省事越好点。
  - 安卓：入口提交后变「已提交…」并禁用（挡住连点两下必然 409），失败自动恢复；
    弹层高度封顶在屏幕一半，选项再多也不会把「取消」顶出屏幕。
  - 网页：选完立刻收起弹层，选项顺序与回传序号保持不变（只回序号，不回文字）。

### Fixed

- **网页端首屏 / 重连后只剩第一条消息**。`d.messages.forEach(makeMsg)` 会把数组下标
  当第二参 `ref` 传给 `makeMsg(m, ref)`，`insertBefore(node, 数字)` 直接抛错，
  后面的消息全被跳过（一直靠 WebSocket 重连才补上）。改成 `forEach(m => makeMsg(m))`。

## [2.6.31] - 2026-12-06

### Changed

- **派活不再往消息前面拼「房间上下文」**（默认 `room_context=off`）。以前每次派活都会
  在成员的会话里加一段 `[房间上下文] 其他成员：… 最近动作：codex task_done；me
  task_created…` 再加 `[我的任务]`，单干时这全是噪音，而且会永久写进成员的历史。
  现在三档由**服务端**配置决定：`off`（默认，原话直发）/ `brief`（只一行成员状态）/
  `full`（再带最近动作）。客户端一个字的判断都不做，只把你说的话原样转过来。
  配置页「基本」里多了这个下拉，改完即生效。

### Fixed

- **「展开全文」点了像没反应**。以前按字数判断要不要折叠：正文 1225 字、阈值 1200，
  折叠只少显示 25 个字，点开肉眼几乎看不出变化。现在：
  - 网页端改成**量真实高度**（`scrollHeight > clientHeight` 才留按钮），不裁就不显示；
  - 安卓端纯文本折叠后检查最后一行**真的有没有省略号**，没截到就收起按钮；
    markdown 的预览预算改成「最多 1200 字，且不超过全文的 3/5」，展开至少多看到四成。

## [2.6.30] - 2026-12-06

### Fixed

- **下拉里的会话名和你桌面版侧栏里的对不上**。同一个会话在 rollout 文件里只能
  读到「第一条用户消息」（比如「开始做吧」），而侧栏显示的是它的自定义名字
  （「持气率预测 (3)」）。面板只读 rollout，于是同一条会话出现两个名字，看起来
  像接错了人。现在优先读 `state_5.sqlite` 的 `threads.name`（只读、`immutable=1`，
  不跟桌面版抢写锁），没有名字才退回首句；首句仍以 `first` 带着，方便认。
  换目标时旧名字也不会继续挂着（以前会报「已接管 A」而实际接的是 B）。

### Changed

- Codex 卡片上补一句说明：这一列就是桌面版侧栏里的对话，接管只是把手机发的话
  续在这条历史后面，不会新开一条；不想搅进主线就先在那里新建一条空对话。

## [2.6.29] - 2026-12-05

### Changed

- **Codex 的接管缩成一个按钮**。以前「成员绑定」里 Codex 那一格摆着三个英文通道
  （`duplex` / `queue` / `cdp`）、一个要手填的 thread id、一个「扫描本机任务」、
  一个「只重新探测」——想接通得先知道这些词是什么意思。现在只有：一个下拉
  （打开就列好最近会话、默认选中当前绑的那条）+ 一个「一键接管」。点下去后台
  一次做完：认会话 → 查 rollout 文件 → 拉 app-server → 写成投递 → 回一行「能不能发」。
  手填 id、换通道这些收进「高级」。

### Fixed

- **Codex 的 CDP 通道是死路，已从产品里删掉**。桌面版（ChatGPT.app）
  `allowDevtools=false`，`--remote-debugging-port` 只在启动瞬间打印一行就关，
  探不到页面。但面板一直摆着这个选项，还写着「自己带调试端口打开 Codex」——
  照着做只会白等一次超时。现在：选项里没有 cdp；接口拒绝写入 `codex: cdp`；
  老配置里残留的值在 `mode_of` 里改判成投递，概览会说明「这条走不通，点一键接管
  改回来」。`cdp_bind.AGENTS` 里的 codex 空壳和那段「不能由面板代劳重启」的提示一并删除。

- **概览的「Codex 投递」卡片收成两行**：绑定会话 / 队列 / 写锁原本各占一格，
  把一张小卡撑成一排仪表；现在归成一句「01a225b3… · 队列 0 条 · 写锁：Codex 桌面版」，
  加一行结论。

### Notes

- 自测：新增 `codex_takeover_selftest.py`（4 例：自动选最近一条并拉起 daemon /
  已绑会话被沿用 / id 过期当场拒绝且配置不动 / cdp 残留被拒绝并改回 queue）；
  `binding_selftest` 第 8、9 项改按新约定断言（cdp 残留改判、codex 不在 CDP 成员表）。

## [2.6.28] - 2026-12-05

### Added

- **投递通道的体检交给服务端**。以前「手机发了没反应」全靠自己琢磨：是没发出去、
  是排队没人接、还是被桌面版占着？现在服务端在派活前就把这些查清楚。
  - **投递前清残留**：上次没人接手的消息会一直躺在 `queue_1.sqlite` 里，下次一投
    就连着跑，用户会看到自己没发过的话被翻出来执行。现在先清掉（只清这条会话，
    别的会话一条不动），并在回复末尾说明「已清掉上次遗留的 N 条」。
  - **排队超过 12 秒先提醒一句**「消息已经排进 Codex 队列，正在等它接手…」，
    不再让人对着空屏猜。
  - **没人接单时给诊断**，不是只丢一句「没人接单」：队列还挂着几条、会话文件有
    没有长、写锁在谁手里（`Codex 桌面版` / `app-server daemon`），并给一条可执行
    的建议。

- **面板新增「Codex 投递」卡片**：绑定的是哪条会话、队列有没有积压、写锁在谁手里，
  一句话说清「现在能不能发、为什么不能」。自检页同步加了「Codex 队列」「Codex
  写锁」两项。

### Notes

- 写锁只用来解释「为什么投了没人接」，不能当成「那条会话正开着」的判据——桌面版
  的 app-server 会在后台挂着最近用过的会话，锁一直是它的。所以提示用的是「切走
  更稳」，不是「必须先切走」。
- 自测：`rollout_selftest` 扩到 9 步（队列按 thread 计数、锁判定、清残留不动别家），
  `codex_queue_selftest` 扩到 4 例（新增「先提醒在等」「清残留」）。

## [2.6.27] - 2026-12-05

### Added

- **Codex 新增「投递」通道（`session_mode.codex = "queue"`）**：把消息用
  `codex queue --thread <id>` 塞进一条**活着的**会话，回复从那条会话的
  rollout（`~/.codex/sessions/**/rollout-*-<thread-id>.jsonl`）里增量读回来。
  和原来的双工（`exec resume`）的区别只有一点，但很关键：**你在 Codex 桌面版 /
  终端里能同时看到手机上发的那些话**，因为是同一个会话在跑。
  - 新增 `drivers/rollout.py`：定位 thread 文件、只读新增完整行、把
    `task_started` / assistant 正文 / `task_complete` 拆出来。半行 JSON 会留着
    等下次读，不会丢正文也不会解析炸。
  - 新增 `sessions.CodexQueueSession`：先确认 app-server 活着（不在就
    `daemon start` 一次），投递后盯 rollout，正文按增量推给客户端。
  - 三条明确的失败路径，都不含糊：daemon 起不来 → 直接说「切回双工或打开桌面版」；
    排进队列但没人接 → 等 `codex_queue_pick_timeout`（默认 45s）报「没人接单」；
    等不到 `task_complete` → 超时并保留已收到的正文。
  - 第一条消息没有 thread 可续（queue 会拒收 `no rollout found`），仍走
    `exec` 建一条会话，之后再转投递。
  - 自检页新增两项：app-server 是否在跑、按 thread id 能不能找到 rollout。

### Notes

- 投递通道**依赖 codex 的 app-server 活着**。Codex 桌面版开着就自带；没开的话
  服务端会试着 `codex app-server daemon start`（需要 `ps` 权限），起不来就报错
  让人切回双工，不会硬投。
- 自测 `codex_queue_selftest.py` 用假 codex 复现真实时序（queue 立刻返回、
  daemon 稍后才跑），覆盖流式、daemon 不在、没人接单三种情况；不花额度。

## [2.6.26] - 2026-12-04

### Fixed

- **手机上永远「执行中」**。派活的全部状态都在进程内存里（`dispatch_bg` 的
  coroutine、驱动的 socket）；服务一重启（升级、崩溃、被 kill），正在跑的任务
  就失去了主人 —— 既不会变 `done` 也不会变 `failed`，只能等 `stale_after`
  （默认 30 分钟）那道超时兜底。这半小时里手机上显示的是「执行中」，人根本分不清
  是还在跑还是早就死了。现在启动时先算总账：状态还是 `running` 的一律判负
  并写明「服务重启，任务被中断（可点重跑）」，同时给派活时插的那条空「流式占位」
  补一句话，不再留一个空白气泡。

### Changed

- 面板重启（升级安装包）不再需要人工盯「有没有任务在跑」：即便是硬重启，
  被打断的任务也会在起来的第一秒就有明确结论。

## [2.6.25] - 2026-12-04

### Fixed

- **老绑定在概览里还是「没绑上」**。2.6.24 只在「一键接管」那一刻补 `session_label`，
  可这个动作早就做过了，状态表里仍是空的；配置再被备份还原一次，`config.sessions`
  也跟着空——概览只能退到「CDP 通道已接管」，看着像没绑。现在概览发现「通道已经是
  cdp、端口也在、但就是没 label」时，自己补一条 `<名字> · CDP <端口>` 写进状态表，
  只补空值、不碰 `config.json`，手机端成员面板也跟着对。
- **手机地址会被占位符盖回去**。`loadOverview()` 无条件写
  `https://<你的机器>.ts.net/`，等于把 `loadTailnet()` 刚填好的真地址又覆盖掉，
  全靠两个 Promise 的先后顺序侥幸看着是对的。现在只有真的拿不到 MagicDNS 名时
  才退回占位符。

## [2.6.24] - 2026-12-04

### Fixed

- **概览上的「绑定会话」永远显示未绑定**。一键接管只写了 `drivers.<agent>`，
  从不往 `config.sessions` 里写东西，而概览和手机端成员面板读的恰恰是那张表里的
  `session_label`。结果就是：通道已经是 CDP、消息能收能发，界面上却一直挂着
  「未绑定会话」。现在接管成功后会补一条（页面标题有信息量就用它，否则写
  `WorkBuddy · CDP 9223`）；用户自己填过显示名的一律不覆盖。前端另加两层兜底：
  `config.sessions.label` → thread id 前 8 位 → 「CDP 通道已接管」。
- **概览的版本号一直是 v1.1.1**。`panel_api.VERSION` 写死在 1.1.1，从那次之后
  再没改过，跟实际装的 2.6.x 差着十几个版本，排查时极容易误导。改成运行时读
  `core/VERSION`（打包时从仓库根拷入），读不到才退回 `0.0.0`。
- **手机地址是个占位符**。概览「访问方式」里给的是
  `https://<你的机器>.ts.net/`，复制过去根本打不开。现在读本机 MagicDNS 名
  （`tailscale status` 的 `Self.DNSName`），拼成
  `http://<dns>:8090/?token=…` 的真实地址；没开 MagicDNS 时才保留原提示。

## [2.6.23] - 2026-12-04

### Added

- **agent 中途要你选的时候，能在手机上直接点**。以前遇到「选 A 还是 B」这种卡片，
  驱动只看到正文不动：手机端一直显示「执行中」，一路等到 timeout，最后把半截话
  当结果落库，而人被卡在这台 Mac 前面。
  现在整条通路是：
  1. 驱动每几轮探一次 `.ask-user-question--waiting`（未作答的选择卡片），
     把题面和可点选项的文字抓出来；
  2. 服务端把这条发成 `fmt="ask"` 的消息推给所有端，`meta.options` 带选项；
  3. 手机 / 网页把它渲染成「问题 + 一排按钮」，点哪个就 `POST /api/answer`
     回一个**序号**（不传文字，免得两个选项文字相同对不上）；
  4. 服务端把序号交给驱动，驱动在 IDE 里点同一个位置的按钮，然后接着读正文；
  5. 那条 ask 消息被改写成「→ 已选择：X」并走 `final` 帧，按钮自然消失。

  **等人回答的时间从 `timeout` 里扣掉**：人在外面半小时才回也接得上，不会
  被判超时。另加 `ask` / `ask_click` 两个配置键（WorkBuddy 已在 profiles 里给好
  默认值，`heal()` 会自动补进现有配置）。
- 回归测试 `drivers/ask_selftest.py`：故意把 `timeout` 设成 10 秒、让人 30 秒后
  才回答，验证「等待不占超时 + 点的是第 2 个选项 + 之后接着读正文」。
- 权限类弹窗不用单独做：这台机器当前是「允许完全访问」（`cr-permission-setting`
  实测），授权类不会拦；真正需要人的只有这种语义选择。

## [2.6.22] - 2026-12-04

### Fixed

- **手机端气泡宽度忽宽忽窄**。同一个人的两条消息，纯文本的按内容收缩、markdown
  的却顶满整行；同一条消息流式输出时是窄的，收尾转成 markdown 那一刻突然变宽。
  根因是宽度上限写在了最里层的 `bubble` TextView 上（`android:maxWidth=262dp`），
  而 markdown 的子视图（`MdRender` 的文本块 / 代码块 / 步骤）和 `rich` 容器都是
  `MATCH_PARENT`——挂在 `wrap_content` 的气泡上时，父容器会先把整行可用宽度
  给出去，于是 markdown 气泡永远满宽、纯文本气泡按内容收缩。
  现在上限收到容器这一层：新增 `MaxWidthLinearLayout`（认 `android:maxWidth`），
  两个气泡布局都用它、上限 288dp（和原来「262dp 文字 + 13dp×2 内边距」等价），
  `rich` 与 `MdRender` 的三类子视图一律改 `WRAP_CONTENT`。
  气泡从此统一「按内容撑开，最多 288dp」，流式与会话结束不会跳宽。
- `versionCode` 15 → 16（之前一直没跟着版本号走）。

## [2.6.21] - 2026-12-04

### Fixed

- **回复被截断成半句话：正文停长不等于说完了**。`drivers/cdp.py` 判断「这条答完
  了」的条件只有一条——正文连续 `settle`（1.5 秒）没变长。可模型调工具、写完一段
  转去思考时，正文会静默十几秒到几分钟；这时收工，落库的就是半截话。
  12-04 00:23 那条回复只剩 39 字（第一段写完就去跑命令了）就是这么来的，
  手机上看到的也是这半句。
  现在停长之后还要看页面在不在生成：`busy` 选择器（WorkBuddy 是
  `.cr-send-button--stop`）还在就继续等，不生成才算收工。另加 `stall_busy`
  （默认 300 秒）上限——busy 选择器配错时不至于每一轮都拖到 `timeout`。
  没配 `busy` 的驱动行为不变。
- 复现脚本按真实 `_ask()` 跑假页面时间线：旧逻辑最终 42 字（截断），
  新逻辑 226 字（完整）。

## [2.6.20] - 2026-12-04

### Fixed

- **手机端「能收不能发」的真正根因：桥接代理把 POST 的请求体整段吞掉了**。
  `android/tsnetbridge/bridge.go` 的 `handle()` 用 `bufio.Reader` 逐行读请求行和
  请求头，读完头之后改用**原始 socket** 去搬剩下的字节。可是 `bufio` 一次读 4KB，
  小请求的头和 body 往往在同一批数据里——于是 body 已经躺在 `r` 的缓冲区里，
  socket 上什么都没有了，`io.Copy(remote, client)` 一个字节也搬不到。
  服务端收到头、`Content-Length` 说要 32 字节，然后就一直等，`await request.json()`
  永远不返回；客户端 20 秒超时 → **「没发出去：timeout」**。
  这解释了全部现象：
  - 服务端推消息走 WS（无 body）→ 手机能收到网页端的话；
  - `GET /api/health`（无 body）→ 探活永远成功，所以 2.6.17~2.6.19 的自愈从不触发
    （隧道一直是好的，压根没断）；
  - `POST /api/send`（有 body）→ body 全丢，消息根本没到过服务端，库里也没有；
  - 网页端不经过这个代理（浏览器直连 8090）→ 一直正常。
  改成 `pipeFromReader(r, client, remote)`：先把缓冲区里剩的吐出去，再继续读
  socket。CONNECT 分支同样换掉（TLS ClientHello 紧跟 CONNECT 时也会丢）。
  已用 Python 照抄两版逻辑做端到端复现：旧版「要 32 字节 body，实收 0 字节 → 服务端
  挂住」，新版「实收 32 字节 → 收到响应」。
  前三个版本（2.6.17 的探活、2.6.18 的 OkHttp 拆分、2.6.19 的自愈）修的是真问题，
  但都不是这一条；探活之所以一直"成功"，正是因为 GET 没有 body。

## [2.6.19] - 2026-12-03

### Fixed

- **手机端彻底发不出去（2.6.17/2.6.18 都没救回来）**：病根是「探活自救」被自己
  关掉了。看门狗原来写成 `if (ws == null) return`，而隧道一断，最先出事的就是
  WS——它 `onFailure` 后 `ws = null`，于是探活循环再也不跑，「探活失败 → 重启隧道」
  这条唯一的自救路径一起停摆，App 只剩无限重连。现在：
  - 看门狗跟 WS 状态解耦，`start()` 起就按 15 秒一跳跑到底；
  - 判死条件改成「连续失败 ≥2 次 **且** 距上次成功超过 30 秒」，既能救，又不会把
    切网时只是慢一点的隧道误判成死掉；
  - 判死时先 `evictAll()` 扔掉握在旧代理上的僵尸 socket，再重启隧道。
- **换网之后隧道假死（12-03 23:30 那次的直接原因）**：内嵌 tsnet 的包是从启动那
  一刻的网卡发出去的。Wi-Fi ⇄ 蜂窝、换热点之后，本地状态照旧 `Running`、界面照旧
  「已连接」，但 Mac 侧看到这台手机是 **offline**（tailnet `LastSeen` 停在断网那一刻，
  `RxBytes` 不再增长），发出去的消息一条都到不了服务端。现在监听系统默认网络变化，
  换网立刻把探活宽限收到 8 秒并马上探一次，不通就自动重启隧道；断线横幅也会写
  「隧道没响应，正在重启…」，不再让用户对着「正在重连」干等。
- **`tsnet.restart()` 一旦启动失败就永久哑火**：原来开头 `if (!running && !starting) return`，
  而启动失败时正好 `running=false`，于是之后所有 restart 都早退，只能重开 App。
  现在无条件重建，并加 15 秒节流，避免看门狗和链路判死同时把节点重启两遍。
- **`POST /api/send` 会挂到 agent 跑完**：带 `/w` 的指令走 `await dispatch()`，而
  `dispatch()` 第一步 `await sess.ensure()` 要连 CDP 调试端口；隧道慢或 Chrome 卡住时
  这一步能拖十几秒，手机端 20 秒超时就把**已经广播出去、已经落库**的那条话标成
  「没发出去」。现在派发丢后台（`dispatch_bg`），并按 agent 加一把锁保证同一成员的
  派发顺序不乱、不会两个 CDP 驱动抢同一个调试端口。

### Added

- **设置页「重启隧道」**：自动恢复的最后一道兜底。链路判死会自己重启，但 Go 侧偶尔
  会卡在某个状态里起不来，这时只能手动来一下——不用卸载重装。点完 4 秒自动重握手。
- **诊断信息里加 `ws=up/down`**：以后再遇到「看着已连接、其实发不出去」，一眼就能
  分清是 WS 断了还是隧道单向死了。

## [2.6.18] - 2026-12-03

### Fixed

- **手机发送报 `没发出去：timeout`（网页端发、手机能收到，反向不行）**：WS 是好的，
  坏的是 HTTP。请求客户端和 WS 共用同一个 `OkHttpClient`，而 WS 为了长连接必须
  `readTimeout = 0`（永不超时），于是 HTTP 请求也跟着「永远等不到超时」；再叠上
  连接池复用，隧道闪断之后池里那条老 socket 就成了僵尸——写得进去、读不回来，
  表现就是发消息卡 20 秒然后 timeout。现在拆成两个客户端：
  - 发请求的 `api`：连接/读/写各有超时、`retryOnConnectionFailure`，连接池设成
    不复用（keepAlive 1s、容量 0），每条请求新拨一次，拨不通立刻失败；
  - WS 的 `http`：保持 `readTimeout = 0` + 20s ping；
  - 每次 WS 重新连上就 `connectionPool.evictAll()`，把上一轮隧道留下的僵尸连接扔掉。
- **服务端留着僵尸 socket**：同一台 tailnet 设备重连时，旧连接会被关掉
  （code 4000），不再出现「三条 ESTABLISHED、每条卡 514 字节、对面早就不读了」
  的情况。只对非本机地址生效，本机多个浏览器标签照旧互不影响。

## [2.6.17] - 2026-12-03

### Fixed

- **手机「发送没效果、聊天框不动」**：不是服务端拒收，是手机那条内嵌隧道
  单向死了——服务端三个 socket 全 ESTABLISHED，每条卡着 514 字节发不出去，
  手机却一直显示「已连接」。ws 握手成功、甚至协议级 ping 都可能看起来正常，
  只有真发一个请求过去才知道对面还在不在。现在连上后每 15 秒走同一条隧道打
  一发 `/api/health`，连续两次不过就主动断开、重连，并让界面把 tsnet 重启一次
  （两分钟内最多一次，避免自己转圈）；口令/身份不对（401/403）不算链路问题，
  不跟着重启。
- **发出去的话要等广播回来才看得见**：现在点发送立刻落一个本地气泡，服务端
  回执到了按内容对掉，失败则撤回气泡、把话还回输入框并提示原因。发送请求也加了
  20 秒超时——以前隧道半死时请求会一直挂着，界面看起来就是「点了没反应」。
- **驱动配置又被「重新探测」改坏**：面板一键接管与扫描写入走的是 `cur.update(draft)`，
  探测自带的 `timeout: 300` 和猜歪的 `reply: div.conversation-show-more-row`
  会把手调好的值整段盖掉（reply 变成「查看更多」那行，读回 0 字）。现在：
  - 一键接管改走 `merge_driver()`，只补空位；
  - `profiles` 的「非正文」判定扩到 `show-more` / `collapse` / `toolbar` 等 UI 行；
  - 自愈把低于 600 秒的 `timeout` 抬回 1800（300 秒会腰斩发版这种十分钟的活儿）。

## [2.6.16] - 2026-12-03

### Removed

- **配对码整条线下线**：面板「设备配对」卡片、手机端「8 位配对码」输入与
  「配对这台设备」按钮、`POST /api/pair`、面板的 `/pair/*` 与 `/devices/*`、
  两份配对自测，全部删掉。理由很实在：同一个 tailnet 的设备凭 Tailscale 身份
  就能进，码从来没被核销过一次（线上 `devices` 表是空的，`pair_codes` 里 4 个
  码全过期没人用），留着只是让人多填一项、多一块看不懂的区域。
  访问控制现在只剩两道，且都是真正在拦人的：**tailnet 身份** 与 **访问口令**。
  面板对应位置改成「访问控制」，只显示服务端 tailnet 邮箱（手机端校验身份用）。

### Fixed

- **手机端断线只说「连接断开，正在重连…」**：现在会把 tailnet 侧的原因顶到
  横幅上——节点没就绪、密钥过期、拨号失败各有各的说法。以前分不清是 Mac 没开、
  服务端没起、还是手机这条隧道掉线，只能反复点重试。
- **tsnet 假死**：本地状态报 Running、tailnet 里其他设备却看不到这台手机
  （12-03 22:20 就是这样：手机在转「正在重连」，Mac 侧 `tailscale status` 显示
  节点 offline）。新增看门狗：连续 120 秒没就绪就自己重启一次，最多三次、
  间隔不短于五分钟；等待授权时不动，免得打断用户刚打开的登录页。
- **单轮 300 秒超时把长任务判死**：WorkBuddy 一轮改五个文件跑十来分钟很正常，
  以前 300 秒没读到正文就落库成「没有读到回复」，答复等于丢了（12-03 01:28
  那次发版就被这个截断）。默认 `timeout` 改 1800 秒，超时文案也改成分清
  「这轮还在跑」和「消息根本没进对话」。

## [2.6.15] - 2026-12-03

### Fixed

- **配置又被「写入」那条路改坏了（同一症状的第三条路）**：2.6.14 只堵了
  `autodiscover --write`，但 `/api/panel/discover` 的写入分支和
  `cdp_bind.write_config()`（面板「一键接管」）同样是「探测结果直接盖上去」。
  对话页还没渲染出回复时，探测会退回整页容器 `div.conversation-page-chrome`
  和空 `user_msg`，一盖就把刚修好的配置打回原形——01:28 点一次「扫描并写入」
  即可复现（配置文件被改回整页容器，运行中的进程靠内存里的自愈才没出错）。
  - 新增 `profiles.sanitize_draft()`：写回前拦掉整页容器与空选择器，其余
    值原样放行，并打印被丢掉的键。
  - 面板 `discover` 与 `takeover.write_config` 改走 `sanitize_draft` +
    `merge_driver`，只补空位、不再整段替换。
  - 自愈结果现在会**写回配置文件**：只替换 `drivers` 段，先备份
    `config.json.bak-<时间戳>` 再原子替换。只修内存不管文件，配置文件会继续
    骗人——面板上显示整页容器，下次自动发现又照着它覆盖一遍。
  - `merge_driver` 从 `drivers/autodiscover.py` 挪到 `drivers/profiles.py`，
    面板不必为一个十几行的合并函数去 import 整个 CDP 驱动。

### Added

- `chatroom/config_selftest.py` 加到 5 项，新增 `sanitize_draft` 的用例。

## [2.6.14] - 2026-12-03

### Fixed

- **`/w` 又串台了（同一症状，病因换了）**：上一版修的是读取逻辑，这一版是配置
  被冲掉。升级重启时跑过一次 `drivers/autodiscover.py --write`，它是**整段替换**，
  把手调好的 `reply` / `user_msg` 换成了猜出来的值（`div.conversation-page-chrome`
  + 空字符串）。`user_msg` 为空 → 不走位置锚定，退回整页差分；基线那次
  `querySelector` 恰好没命中，`before=""`，于是第一次轮询把页面上可见的**上一轮
  整段答复**当成了本轮正文——3 秒交卷、2661 字全是上一轮的话。
  - 新增 `chatroom/drivers/profiles.py`：已知应用配置档 + `heal()`。`reply` 落在
    整页容器名单（`body` / `html` / `#root` / `#app` / `div.conversation-page-chrome`）
    或 `user_msg` 为空时，换回真正的正文与用户气泡选择器；其余键只补空位，
    手调过的非空值一个不动，重复执行幂等。
  - `server.py` 在启动加载配置后与 `apply_config()` 里各跑一次自愈，改了哪些键
    打一条 warning 说明原因。
  - `drivers/autodiscover.py` 写入改成 `merge_driver()`：只补空位，整页容器连空位
    都不填，要覆盖必须显式 `--force`。猜出来的选择器从此不会再覆盖调好的那份。
  - `drivers/cdp.py`：显式把 `reply` 配成整页容器时，`ask()` 直接报错并指出改哪儿
    （确实想整页差分就显式加 `allow_page_diff: true`）。没配 `reply` 的历史写法
    行为不变。

### Added

- `chatroom/config_selftest.py`：把配置自愈与自动发现合并钉住（自愈、幂等、
  只补空位、`--force` 才覆盖），4 项。

## [2.6.13] - 2026-12-03

### Fixed

- **`/w` 问 A 答 B（信息串台）**：用户在 agent 还在生成时发来一条消息，这条消息
  先入列，正在生成的那轮回复才继续往下长——整段 innerText 做差分看到的「新增
  文字」其实是**上一轮的答复**。真机表现是「/w 测试」等了 12 分钟，最后把上一轮
  的长回复当成答复回给了手机。现在按 DOM 位置锚定：只读「最后一条用户气泡之后」
  的助手节点；锚点被虚拟列表卸载时，退回「整列节点 - 发送前已存在的那些」。
- **生成中不再硬发**：`cr-send-button--stop` 可见就说明在生成，先等它空下来再发。
  硬发会被排进队列，气泡立刻出现、答复要等上一轮跑完，中间任何一次读取都可能
  抓到上一轮的内容。等太久（默认 240 秒）直接报错说明原因，不静默排队。
- **回复正文里的「已完成 22s」**：那是过程折叠面板的标题，属于界面状态不是答复。
  配置 `skip_reply` 后整段跳过 `.cr-collapse`，手机不再收到这类噪声。
- **结构化抽取可能拼进整列历史**：markdown 抽取改成先由抓取层标记「这一轮」的
  节点、再按标记读，筛选逻辑只写一份；另加长度量级校验，异常时退回纯文本。

### Changed

- 驱动新增两个配置项：`busy`（生成中的状态选择器）与 `busy_wait`（最多等多久）。

## [2.6.12] - 2026-12-03

### Fixed

- **`/w` 回复变成「(无输出)」**：WorkBuddy 的 `reply` 选择器配成了整页
  `div.conversation-page-chrome`，把用户自己的消息、工具栏全算进「回复区」，
  差分出来的东西没意义；空结果还被静默写成「(无输出)」，看着像 agent 在敷衍。
  现在改成助手消息容器 `[data-assistant-content="true"]`，并补上用户气泡
  `div.cr-self-message` 用于确认「消息真的进了列表」。
- 读不到回复时不再静默：消息里直接写清是「消息没确认送达」「页面一个字符没变
  （选择器圈错了）」还是「页面变了但没抽出正文」，并带上读写前后的字数与耗时。
- 面板成员列表的「通道」列显示错误：CDP 成员被标成「双工（服务端拉起）」，
  和详情卡里的「CDP 直控」自相矛盾。运行时的 `kind`（派活方式）和配置里的
  `session_mode`（通道名）现在分开用了。

### Changed

- CDP 成员的在线状态改看调试端口连通性。以前只看 `last_seen`，空闲五分钟就
  灰成「未连接」，而端口明明开着——三个成员全灰，看着像整条链路断了。

## [2.6.11] - 2026-12-03


### Added

- 面板「设备配对」多一行**配对状态**：直接说明现在是「凭 tailnet 身份就能连」还是
  「只认已登记的设备和令牌」，不用再靠猜。配对码说明也改成一句「码只用一次，
  配对后是长期令牌」。

## [2.6.10] - 2026-12-03

### Fixed

- **打包后的服务端找不到 `tailscale` 命令**：Finder 启动的 App 里 PATH 只有
  `/usr/bin:/bin:/usr/sbin:/sbin`，而 CLI 装在 `/usr/local/bin`。结果面板一直显示
  「Tailscale 未登录」、tailnet 身份恒为空，手机走 tailnet 的鉴权分支从来没生效过，
  没填口令就是 401。现在按 `/usr/local/bin`、`/opt/homebrew/bin`、
  `/Applications/Tailscale.app/Contents/MacOS/Tailscale` 逐个兜底。
- 面板生成配对码时把真实失败原因一起显示，不再用「未登录」概括所有情况。

### Added

- 安卓「高级设置」补回**访问口令**输入框。之前口令没有任何入口能写，服务端是
  token 模式时手机只能靠 tailnet 身份，身份解析失败就彻底没救。
- 连接失败的提示补一条：401 / 403 说明服务端没认出设备，该填口令或配对。

## [2.6.9] - 2026-12-02

### Changed

- **安卓连接页重做**：原来一屏塞了 6 个按钮、4 个输入框和一堆说明，第一次打开
  根本不知道该点哪里。现在只有：
  - 一张状态卡，一句话说清现在到哪一步
  - 一个主按钮，文案随状态变：`登录 Tailscale` → `查找我的电脑` → `连接`，
    点它就行，不用自己判断流程
  - 「高级设置」折叠区：服务器地址、服务端邮箱、配对码、后台保活、检查更新、
    诊断信息、Tailscale 日志。默认收起
  - 标题从「服务器设置」改成「连接」
- 口令直连的老配置（没开内嵌 Tailscale）主按钮直接显示「连接」，不会误导用户
  去登录

## [2.6.8] - 2026-12-02

### Fixed

- **安卓「浏览器显示登录成功，App 却一直等认证」的真正原因**：不是界面判断错
  （2.6.7 修的是次要问题），而是到控制平面 `controlplane.tailscale.com` 的
  `machine/register` 请求根本发不出去。日志：
  `read tcp [2408:...]:48620->[2606:b740:49::116]:80: read: software caused
  connection abort`——国内运营商到 Google Cloud 的 IPv6 常是「SYN 能过、随后
  被 abort」。控制平面连接走的是 `SystemDial`，之前直接交给系统默认拨号，
  于是每次都落在 IPv6 上，重试几十次也没有一次成功。
  - 宿主网络拨号改为**只按 A 记录拨 IPv4**，IPv6 仅在完全查不到 A 记录时使用
  - 拨号失败/成功各留一行日志（按主机去重，不刷屏），下次再卡住一眼能看出断在
    解析、连接还是 TLS
- 设置页在「等待认证」时直接把拨号错误显示出来，不再让人以为是自己没点授权
- **服务端 `auth.mode=tailscale/both` 一直没生效**：`tailscale status --json` 的
  `Peer` 是对象（nodekey → peer），代码却按数组迭代，拿到的是 key 字符串，全被
  跳过；身份字段也应该用 `UserID` 去 `User` 表查、地址在 `TailscaleIPs` 里。
  结果 `_peers` 永远是空表，tailnet 身份一次都没认出来，所有请求都落回 token。
  自测的假 JSON 也是错的形状，所以一直全绿——两处假数据都已改成真实结构。
- **内嵌 Tailscale 下把口令清空导致 401**：服务端默认 token 模式，客户端却在
  内嵌模式下不发送 `x-token`，连接必然被拒。现在有口令就发，tailscale 模式的
  服务端会忽略这个头。

### Changed

- 服务端鉴权建议用 `both`：同一 tailnet 的设备凭身份直接过，本机面板和其他
  设备仍可用口令。手机端因此不用再手动填 token。

## [2.6.7] - 2026-12-02

### Fixed

- **安卓登录成功后界面还停在「还没登录」**：`ipnlocal` 把需要登录时的 `auth_url`
  记在状态里，登录完成后并不会清掉。手机端一律按「有 auth_url = 还没登录」判断，
  于是浏览器里已经 `Login successful`、节点其实已经 `Running`，界面却永远停在
  「在浏览器里完成认证」，点「发现服务端」也被挡回去。
  - Go 侧：状态是 `Running` 就把 `auth_url` 抹掉，别让上一轮的残留继续误导
  - Kotlin 侧：先判 `ready`（真连上了），再判 `auth_url`；顺序反了就会出现
    「明明连上、界面说没登录」这种自相矛盾
- 节点密钥过期时给一句明确的「登录已过期」，不再笼统显示状态名

### Changed

- **不用再手填「服务端 Tailscale 账号邮箱」**：两台设备在同一个 tailnet、同一个
  账号下，浏览器登录时账号就已经确定了，直接取本机登录邮箱自动回填并发起发现。
  字段留着（可留空），只有多账号 tailnet 才需要手动指定。
- 打开设置页只要还没配地址就自动发现一次；节点从启动中变成就绪也会自动接着发现，
  不用再点第二次。
- 设置页新增「复制诊断信息」：一次拷走版本、状态、proxy 端口、baseUrl 和
  `bridge.log` 最后一段。没连上时日志默认铺在页面底部，不再只有崩溃才显示。

## [2.6.6] - 2026-12-02

### Fixed

- **安卓打开就闪退（`libgojni.so` 里 `runtime.raise`）**：2.6.5 的补丁只是把
  `netmon.New()` 的失败降级成 `netmon.NewStatic()`，拿到的是一个**没有任何网卡**
  的空快照。`tsnet.Start()` 于是继续往下走，进入 `wgengine` / `magicsock` 时踩到
  未捕获的 Go panic，运行时直接 abort 整个进程——Kotlin 的 `try/catch` 拦不住
  Go 的 panic，所以表现是「打开就闪退」。
  正确做法是 tailscale 官方为这个场景准备的 `feature/androidbin`：网卡枚举被
  系统拒绝时，它用「拨一个 UDP socket 让内核挑出口地址」的办法造一个合成网卡
  （不发包，app 有权限），和 tailscaled 在 Android 上跑的是同一套代码；同时带进
  `androiddns`（Android 没有 `/etc/resolv.conf`）和系统证书库。`bridge.go` 现在
  blank import 它，`build-aar.sh` 不再需要拷 tailscale 打补丁。
- **启动时崩溃会把用户锁在门外**：Go 侧每个导出方法都加了 `recover`，panic 变成
  `StatusJSON` 里的一条错误而不是杀进程；`tsnet` 的日志改写到
  `filesDir/tsnet/bridge.log`（原来是 `logger.Discard`，崩溃后什么都看不到）；
  启动前落一个 `start.pending` 标记，正常返回 5 秒后删除，下一次启动发现标记还在
  就跳过自动启动，先把界面交出来。
- **`HOME` / `TMPDIR` / `XDG_*` 在 Android 上不存在**：logpolicy 找「安全目录」存
  日志状态时一路回退到 `panic: no safe place to store log state`。启动前统一指到
  App 私有目录。
- 设置页在 Tailscale 起不来时，直接显示 Go 日志的最后一段（可长按选中复制），
  不用再靠猜。

## [2.6.5] - 2026-12-02

### Fixed

- **安卓内嵌 Tailscale 永远起不来，状态行一直刷「Tailscale 没启动成功，正在重试」**：
  Android 的 SELinux 不允许普通 app 直接开 `NETLINK_ROUTE` socket，Go 标准库
  `net.Interfaces()` 于是报 `route ip+net: netlinkrib: permission denied`。
  tailscale 的 `netmon.New()` 在启动时就要枚举网卡，拿不到就返回错误，
  `tsnet.Server.Start()` 跟着失败——而且每次重试都在同一个地方失败，重试再多也没用。
  现在构建时把 tailscale `vendor` 下来打一个补丁：`netmon.New()` 失败就降级成
  `netmon.NewStatic()`（tailscale 自己为「无 netlink 权限的沙箱 / 不需要响应网络变化的
  userspace 程序」准备的口子）。tsnet 本来就是 userspace 网络栈，不靠系统路由表转发。
  代价是拿不到默认网关，P2P 直连可能退化成 DERP 中继，房间这种低频请求够用。
  补丁脚本在 `android/tsnetbridge/patch-netmon-android.py`，`build-aar.sh` 每次
  现 `go mod vendor` + 打补丁，`vendor/` 不进版本库。

## [2.6.4] - 2026-12-02

### Fixed

- **应用内更新被系统拒绝，要求先卸载已安装版本**：CI 每次都在临时 runner 上现生成
  debug keystore，导致每个 Release 的 APK 签名都不一样，覆盖安装必然报
  `INSTALL_FAILED_UPDATE_INCOMPATIBLE`。现在固定一把签名密钥：本地放
  `android/agentroom.jks`（不进仓库），CI 从 `ANDROID_KEYSTORE_BASE64` /
  `ANDROID_KEYSTORE_PASSWORD` 两个 Secrets 还原，debug 和 release 都签同一把 key。
- **签名不一致时给出可操作提示**：下载完先比对已装版本的签名，不一致就说明
  「旧版是临时密钥签的，需要卸载一次」，并给「打开应用信息」和「用浏览器打开」
  两个入口，不再让系统弹一句「应用未安装」了事。

> 升级到 2.6.4 需要**卸载一次**旧版本（签名换了，系统不允许覆盖），之后更新都能直接装。
> 卸载会清掉 App 内的 Tailscale 登录状态，房间消息都在服务端不受影响。

## [2.6.3] - 2026-12-02

### Fixed

- **点「发现服务端」毫无反应、浏览器也不弹、状态停在 `not-started`**：
  `EmbeddedTailscale.start()` 先把 `running` 置 true，`bridge.start()` 一旦抛异常就直接
  return，`running` 不复位——之后每次 `start()` 都早退；`login()` 里的
  `runCatching { bridge.startLogin() }` 又把异常吞掉。结果节点永远起不来，点按钮
  什么都不发生，也没有任何错误提示。现在启动放后台线程、失败复位并保留错误原文，
  登录失败会把原因显示在状态行。
- **Go 侧 `Start()` 全程持锁**：`s.Start()` 变慢时，主线程每秒调用的
  `StatusJSON()` / `ProxyPort()` 会卡在 `b.mu` 上，界面直接冻住。改成只在读写字段时
  加锁，启动期间状态报 `Starting` 而不是 `not-started`。
- **状态文案**：`not-started`（没起来，点登录重试）、`Starting`（正在启动）、
  `NeedsLogin`（等浏览器认证）分开显示；有认证 URL 时优先提示去浏览器，
  不再被「未登录」那句盖住。
- **点「发现」时节点没起来会重试启动**，并在就绪后自动继续发现，不用再点一次。

## [2.6.2] - 2026-12-02

### Changed

- **更新在 App 内完成，不再跳浏览器**：点「立即更新」后 App 自己把 APK 下到
  `cache/updates`，弹窗显示百分比和已下载/总大小，可取消；下完先校验包名是
  本应用、文件大于 1 MB，再用 `FileProvider` 交给系统安装器。
  GitHub 仍然只是**下载源**（Release 资产），不再需要你开浏览器手动点。
  失败时给「重试 / 用浏览器打开」两个出口，下载走系统网络，不占 tailnet 代理。
- **首次安装会引导授权**：Android 8+ 要单独允许「安装未知应用」，没开就跳到
  本应用的授权页，回来再点一次即可。
- Android 不允许普通应用静默安装，最后那一步必须由系统安装器确认——这是平台
  限制，不是没做。能做到的上限就是「应用内下载 + 一键唤起安装器」。

## [2.6.1] - 2026-12-02

### Fixed

- **点「发现服务端」只弹一句提示、没有任何进展**：`peers()` 把所有失败都吞成
  空列表，界面一律说「桥接库不支持自动发现」，真实原因（节点没就绪、读状态失败、
  tailnet 里没设备、邮箱对不上）全被盖掉。现在三种情况分开：没有接口 / 读取失败
  （带 Go 侧错误原文）/ 真的没设备；邮箱不匹配时还会把 tailnet 里实际有哪些邮箱列出来。
- **设置页的 Tailscale 状态行一直是隐藏的**：布局里 `visibility="gone"`，代码只改
  文字从没设成可见，所以登录状态看不见，只剩一闪而过的 toast。现在常显，
  点「发现」时按实时状态刷新。
- **就绪判断用了缓存的 `lastTsStatus`**：设置页开着放一会儿就会误判成「未就绪」。
  改成每次点击读一次实时状态。
- **提示文案**：`tailnet 邮箱` → `Tailscale 账号邮箱`，App 与面板统一；说明里点明
  tailnet 就是登录 Tailscale 后那个私有网络。

### Changed

- CI 在打 APK 前校验 AAR 里确实导出了 `Bridge.peersJSON`，没有就直接失败——
  否则包能编能装，但自动发现永远退化成手动填地址。

## [2.6.0] - 2026-12-02

### Added

- **安卓不用填服务器地址了**：设置页只留 Tailscale。填服务端 tailnet 邮箱、
  登录 Tailscale 后点「发现服务端」，App 在 tailnet 里按邮箱筛出候选设备，
  逐个探活 8090 端口，找到就把地址填好。个人电脑不需要域名或公网 IP。
  手动地址收进「高级」折叠区，只在自动发现不可用时用。
  Go 桥接层加了 `PeersJSON()` 列出设备；Kotlin 用反射调用，旧 AAR 上会
  降级成手动填地址而不崩，CI 重编 AAR 后功能生效。
- **应用内检查新版本**：启动时和切回前台查 GitHub 最新 Release（24 小时节流），
  有新 APK 就弹窗提示跳转下载；设置页也能手动查并显示结果。
  版本比较按三段数字（2.10.0 > 2.9.0），解析不出一律不提示。
  更新检查走系统网络——内嵌 tsnet 的代理只通 tailnet，访问不了 api.github.com。

### Fixed

- **同一 agent 连着派两条会互相打断**：双工/CDP 的会话共用输入框和一条 WebSocket，
  以前两条 `ask()` 并发时，第二条模拟点击会打断第一条的生成、回复串线，
  两条任务还都标成 done。现在按 agent 串行：忙的时候第二条留 `queued`，
  房间提示「正在忙，已排队」，第一条跑完自动接着派。协作式不受影响。
  `CDPDriver.ask()` 自己也持锁，防止别的代码路径绕过派活层直接调用。

### Changed

- **发言和派活分开**：不带 `/c` `/w` `/a` 的消息只进房间，不建任务、不执行任何命令。
  以前无前缀会默认派给所有 `auto_agents`，现在这个行为连同安卓「交给全部」按钮、
  面板的「自动分发成员」配置和 `auto_agents` 字段一起取消。
- 危险指令拦截只对显式派活生效；批准时按原目标入队，不再写死派给 codex。

## [2.5.0] - 2026-12-02

### Added

- **可以翻更早的消息**：网页和安卓在列表顶部都有「加载更早的消息」。
  服务端新增 `GET /api/messages?before=<最早那条 id>&limit=60`，返回这一页之前的消息和
  `has_more`。游标用消息 id 而不是页码——翻历史的时候房间里还在收新消息，
  页码会被顶得重复或漏项。加载后把视点放回原来那条，不会突然跳到底部。
- 历史入口浮在列表顶端，安卓端不占 RecyclerView 的一行，所以展开态和行号索引不会受影响。
- **非文本产物可以拿下来了**：agent 生成的文件、命令的完整输出、改动过的文件会落盘，
  聊天里给一张卡片（文件名 / 大小 / 来源 / 任务），点一下走带鉴权的 HTTP 下载。
  服务端新增 `POST /api/artifacts`（base64 上传）、`GET /api/artifacts/{id}`（下载）、
  `GET /api/artifacts`（列表）、`DELETE /api/artifacts/{id}`（清理）。
  MCP 多一个 `room_upload(path, task_id)`，CLI 多一个 `upload` 子命令。
  文件本体不进 WS 帧——消息里只有 id，重连重放不会把文件再传一遍。
  单个上限 50MB；HTML/SVG 不内联预览（XSS），只允许纯文本一类预览。
- **图片产物有缩略图和大图**：按文件头认图片（不看扩展名），服务端按 id 缓存
  480px JPEG 缩略图，点一下看原图。安卓端异步解码、复用行会校验 id 不串图。
  没装 Pillow 时退回原图内联预览，功能不中断，只是不做降采样。

- **超长消息默认折叠**：超过 1200 字或 24 行时，气泡只显示前一段，下面挂一个
  「展开全文（N 字）」。网页和安卓用同一组阈值。展开是纯本地行为：内容从头到尾
  都在页面/DOM 里，不重新请求，所以不会出现「展开后和刚才不是同一份」。
  折叠只是视觉裁切，**不是截断**——存库、广播、接口一律给原文。

### Fixed

- **命令行拉消息会无声丢掉后半段**：`room_pull` 走 CLI 摘要时只显示前 500 字，
  以前不吭声。现在会标明「还有 N 字，共 M 字；用 `--json` 看全文」。
- 自测补两条：端到端第 9 项（5339 字消息原样往返 + 摘要标明截断）、
  界面自测的折叠组（验 `textContent` 长度，防止「有展开按钮但正文已经被截掉」）。
  历史分页另有端到端第 10 项（翻 2 页无重无漏 + limit 上限）和界面自测的
  视点保持检查；产物是第 11 项（上传、鉴权下载、路径剥离、非法 base64、删除），
  第 12 项验图片靠魔数识别与缩略图缓存；界面的产物卡片组还验了带 token 的
  缩略图地址和「看大图」入口。

## [2.4.0] - 2026-12-02

### Added

- **任务结束会通知到手机**：以前发完一句话就得盯着屏幕——切到微信、锁屏、去干别的，
  干完了也不知道。现在任务结束（完成 / 失败 / 超时判负）会弹一条通知，点一下回到会话。
  服务端为此单发一帧 `task_end`（`task / agent / status / text / seconds`），
  不复用 `final`：`final` 是「替换气泡内容」，协作式任务根本没有流式气泡，
  两件事混在一帧里，前端迟早要猜这个 `final` 到底是不是终点。
- **安卓端后台保活**：前台服务挂一条「保持连接中」，进程不被 Doze 冻住，WebSocket
  才能在后台收消息。设置里可以关（关掉就只在打开 App 时收消息，省电但不提醒）。
  第一次开启会申请通知权限——Android 13 起不给权限，通知会被静默丢掉。
- **界面/配置**：新增 `scheduler.stale_after`（默认 1800 秒），面板校验里一并认。

### Fixed

- **改派之后，旧执行者的结果会把状态改回去**：任务被手动改派、或者超时转给兜底成员后，
  原来那个人手里那一份迟早也会跑完并把结果交回来。以前直接 `set_task('done')`，
  最后写的人赢——改派方拿到的是一份属于上一个人的结论，同一件事还会被通知两次。
  现在所有交结果都要过 `db.finish_task()` 这道闸：负责人对不上、或已在终态，
  结果只作为普通消息留在房间里（看得见、能追），任务状态不动，也不发 `task_end`。
  同时它让重复 `room_done` 变成幂等——agent 重试一次不会把已完成的任务再刷一遍。
- **MCP 的 `room_done` 不再假装成功**：回执被忽略时返回「结果没被采纳：…」，
  否则模型会以为交完了，下次 `room_pull` 又看到同一条任务，再干一遍。
- **领走后没有回音的任务会永远停在「运行中」**：改派只看 `queued`，救不了 `running`。
  现在 `scheduler` 会把超时未回报的任务判负、在房间里说明、并发 `task_end`——
  手机才知道「它卡住了」，而不是一直转圈。
- 自测补两条：`selftest` 第 7 项（改派后旧回执被拒、状态仍归新负责人）、
  第 8 项（真 WS 收到 `task_end` 帧）；`scheduler_selftest` 第 5 项（领走不回音被判负）。

## [2.3.0] - 2026-12-02

### Changed

- **「思考中」改成「执行中」**：agent 收到任务后先挂的那个壳，之前写「思考中」，
  但它在跑命令、在改文件的时候也一直挂着——那会儿并不是在「想」。换成「执行中」
  之后和实际情况对得上，网页端和安卓端同步改。
- **Codex 改成走 CDP 直控，操作方式和 WorkBuddy 一样**：以前 Codex 只能由服务端
  拉起 `codex exec` 子进程（双工），每句话重开一个进程，中间过程看不见，也没法和
  你正开着的那个对话对上。现在它和 Antigravity / WorkBuddy 走同一条驱动：
  带 `--remote-debugging-port=9224` 打开对话界面，面板「一键接管」探好选择器就能读写
  眼前这个会话。`config.example.json` 里 `session_mode.codex` 已改为 `cdp`。
  - Codex 没有独立的 `.app`：面板不会替它退出重启（拿空路径去 `pgrep` 会误杀一堆
    无关进程）。端口没开时直接说明该怎么做，不再尝试 `quit_app` / `open -a`。
  - 老配置不受影响：`session_mode.codex` 还写着 `duplex` 的照旧跑 `codex exec`；
    整个键都没有的（更早的配置）也会兜底成双工，不会静默变成协作式把任务卡在队列里。
- **面板显示和实际派活用同一个判断**（`sessions.mode_of`）：以前面板自己写了个
  `get(...) or "cooperative"`，缺省时会把 Codex 显示成协作式，对着假状态排查很费劲。
- `doctor.py` 把 Codex 纳入 CDP 检查；走 CDP 时不再因为 PATH 里没有 `codex` 命令报错。

### Fixed

- **「执行中」气泡的文字被当成答复抽走**：聊天窗先挂一个写着「执行中」的壳，
  结构化抽取（DOM → markdown）把它当正文收了进去，落库的答复里混着这三个字。
  现在两个读取口径（`innerText` 差分与结构化抽取）共用同一套占位识别：
  - 认结构不认文案：`data-placeholder` / `data-skeleton` / `data-loading` /
    `data-thinking` / `data-busy` 属性，或 `placeholder` / `skeleton` / `typing` /
    `thinking` / `generating` 类名。气泡上写什么字都不影响判断。
  - 只判断根节点不够：`reply` 选择器命中的常是容器，占位壳是它的子节点，子节点的
    文字会通过父节点的 `innerText` 混进来。现在先把容器内的占位子树 `display:none`
    再读，读完按记录的原值还原（不能一律设成 `''`，那会覆盖样式表里的 `display`）。
  - 驱动配置新增可选的 `skip_reply`，按各家 DOM 补一条选择器更稳；不填也能用。
- 新增 `drivers_selftest` 第 12 项：mock 页面故意把写着「执行中」的占位壳**留在 DOM
  里不删**，要求驱动读到真答复且不混进占位文字——靠巧合通过的实现会被这一项打回。
- 新增 `binding_selftest` 第 8、9 项：验证 `codex` 切 `cdp` 后交给 `CDPSession`、
  缺省时仍是 `DuplexSession`，以及不可启动的成员不会去「退出重启」。

## [2.2.1] - 2026-12-01

### Fixed

- **WorkBuddy 偶尔回一句「(无输出)」**：聊天窗收到任务后会先挂一个空壳气泡
  （思考中/准备中），正文还是空字符串。读回复时把所有命中节点拼起来，空壳
  只贡献了一个换行符——diff 于是有了 **1 个字符的增长**，settle（1.5 s）一到
  就判定「说完了」，交出去的是一句空白。任务明明还在跑，房间却记成空回复。
  现在空节点不参与拼接，空白增长也不算答复；占位期读到的空白会继续等
  （最多 120 s，可配 `empty_grace`），不再把 300 s 的超时白耗光。
- **点发送可能点在空处**：`click_real` 取的是元素视口坐标，按钮在折叠线以下
  时算出来的 y 超出视口，鼠标事件打在空白处——表现是「发送键点过了，字还留
  在输入框里」。现在先 `scrollIntoView` 再取坐标，落点不在视口内就退回回车。
- 新增 `drivers_selftest` 第 11 项：mock 页面里先挂 3.5 s 空占位气泡再出字，
  要求驱动等到真答复——修复前这一项返回的是空字符串。

### Changed

- `build.sh` 不再 `rm -rf core build dist`、也不再给 PyInstaller 加 `--clean`：
  前者和后者都会去批量删目录，在开了删除保护的机器上直接被拦下（构建中断）。
  `core/` 交给 `rsync --delete` 同步，`dist/` 交给 `--noconfirm` 覆盖。

## [2.2.0] - 2026-12-01

### Added

- **思考中的气泡**：agent 在跑、但还没吐字的时候，气泡不再是「一个空盒子」，
  而是三个点上下呼吸 + 「思考中」。判断依据只有一条——还有没有新内容：
  消息刚建好、或者沉默超过 1.5 秒（模型在推理、命令在跑），它就会出现；
  一有内容立刻收起，字在流动的时候它只是噪音。
  已经有正文时，提示挂在气泡下面而不是插进文字里。
- 动画是必要的：一点动静都没有和「卡死」在屏幕上长得一样，有节奏地动才分得清。
- 新增 `ui_selftest.py`：真 Chrome 里跑真页面脚本，验证思考态的出现与收起时机。
- **macOS 自包含包**（`packaging/frozen_mac/`）：`./build.sh` 用 PyInstaller 把
  Python 运行时、fastapi/uvicorn/mcp/pywebview 和整个 `chatroom/` 内核打进
  `dist/Agent Room.app`（约 56 MB），双击即用。原来的薄壳包只有 772 KB，首次
  启动才联网建 venv 装依赖，一旦本机 `python3` 是 3.9（macOS 自带）就会在
  `mcp requires >=3.10` 上失败——「装完不能用」就是这么来的。
- 同一个二进制承载两条命令：默认起桌面窗口 + 服务，`--mcp --agent <名>`
  起 MCP stdio 服务器，所以 WorkBuddy 的 MCP 注册可以指向 `.app` 里的可执行
  文件，不再依赖任何 venv。
- `./build.sh --dmg` 直接产出 Release 用的 `AgentRoom-<版本>-mac.dmg`。

### Fixed

- **安卓端「执行过程」从来没能显示过**：`final` 帧带的是数组，却被传给了只认
  对象/字符串的 `Json.steps()`，每次都得到空列表。改用 `Json.stepList()`。
- 网页端收到 chunk 后思考态不消失：气泡里的「思考中」三个字被当成了正文，
  删之前一看「有字」就收手了。改成按子节点判断，动画节点不算正文。

## [2.1.0] - 2026-12-01

### Added

- **消息保真（原样呈现）**：以前手机上看到的是 agent 回复的 `innerText`，加粗、标题、
  列表层级、代码围栏全部丢失，链接连地址都没有。现在整条链路按「抓 → 传 → 渲染」重做：
  - 抓取：CDP 注入 JS 把回复 DOM 走成结构块（标题 / 段落 / 代码块 / 表格 / 列表 / 引用），
    再由纯函数拼成 markdown。代码块的缩进与 Tab 原样保留，链接保留 href。
  - 传输：消息新增 `fmt` 列（`markdown` / `plain`），随 `final` 帧一起下发。
    渲染方式由服务端声明，客户端不靠猜（靠猜的后果是把带反引号的普通文本当代码块）。
  - 渲染：网页端自带 `md.js`（无 CDN 依赖），安卓端 `MdRender` 用 Spannable 手写。
    代码块等宽、不折行、可横向滚动、可整段复制；表格对齐；链接可点。
- **执行过程可见**：codex 的工具调用折叠成「执行过程」跟在答复下面（默认收起，点击展开），
  记录命令、文件操作、退出码。正文保持干净，过程不丢。
- **「查看原文」开关**：任何渲染都可能是错的，所以每条 markdown 消息都能一键切回未经解析的原文。
- 流式阶段仍是纯文本追加，`final` 到了再整体渲染一次——半截的 ``` 会让样式反复横跳。
- 新增 `fidelity_selftest.py`（结构转换 / 迁移 / 存储往返）与 `client/md_test.js`（40 项渲染断言）。

### Notes

- 富文本抽取依赖目标页面的标签结构，默认开启；真机上若抽取结果不对，
  可在配置里用 `structured: false` 退回纯文本（`innerText`），其余能力不受影响。
- `fmt` 列是幂等迁移（`PRAGMA table_info` 查列再补），老库直接启动即可，历史消息回落 `plain`。
- 危险协议（`javascript:` / `data:` / `vbscript:`）在数据层与渲染层双重拦截；
  图片一律退化成文字占位，不加载远程资源（避免被用来探测机器是否在线）。


## [2.0.3] - 2026-12-01

### Added

- **设备配对**：服务端本机面板生成 8 位一次性码（5 分钟、单次），手机用它换取设备令牌，
  令牌只存哈希、可按设备撤销。令牌存在 Android Keystore 加密存储里。
- **客户端校验服务端身份**：连接前用内嵌 tsnet 查目标 IP / MagicDNS 的 Tailscale
  登录邮箱，与配置的期望邮箱不一致就拒绝连接，不发送配对码或令牌。
- 面板新增「设备配对」卡片：显示本机 tailnet 邮箱、生成配对码、列出并撤销设备。
- `auth.mode=tailscale/both` 且 `allowed_users` 留空时启动告警。
- `/api/health` 不再返回成员和统计信息（本机探活接口无法带 token）。

### Fixed

- **撤销全部设备不得解除强制配对**：原先用「有没有未撤销设备」判断是否强制配对，
  把最后一台设备撤销后会退回「白名单内成员直接进」的状态，等于撤销动作反而把门打开。
  现在第一次配对成功即写入持久标记，只有面板上显式的「清空所有设备并重置配对」才解除。
- WebSocket 与 HTTP 改为共用同一个取源地址的入口，避免两条鉴权路径分叉
  （分叉的后果是「HTTP 通了但收不到推送」这种半通状态）。


## [2.0.2] - 2026-12-01

### Added

- **安卓端内嵌 Tailscale 客户端**：用 Go 的 `tsnet` + gomobile 编成 AAR，
  App 内点「登录」会弹浏览器认证，不用装官方 Tailscale App，也不占系统 VPN 槽位。
- 本地 HTTP 代理把 OkHttp 的 HTTP / WebSocket 流量送进 tailnet，节点状态和登录状态
  存在 App 私有目录里，重启不用重新认证。

### Notes

- APK 因为内嵌 Go 运行时和四个 ABI 的 `.so`，体积约 21 MB，只保留 arm64-v8a ABI。
- `tsnetbridge.aar` 是构建产物，不进版本库；重新生成见
  `android/tsnetbridge/build-aar.sh`（需要 Go、gomobile、Android NDK）。


## [2.0.1] - 2026-12-01

### Added

- **Tailscale 身份鉴权**：服务端 `auth.mode` 支持 `token` / `tailscale` / `both`。
  `tailscale` 模式下用 `tailscale status --json` 把对端 IP 映射到 tailnet 用户，
  手机登录 Tailscale 后不必再填共享口令；可配 `allowed_users` 限定账号。
- 安卓设置弹窗增加「用 Tailscale 登录（不填口令）」开关。
- 新增 `tailscale_auth_selftest.py` 与 `auth_mode_selftest.py`，两份都不需要真的装 Tailscale。

### Notes

- 鉴权查不到身份一律拒绝（fail closed）；Tailscale 没装 / 没登录时不会退化成放行。
- 本机面板仍只认 127.0.0.1，不受新模式影响。
- 用 Tailscale 直连时不要叠 Serve/Funnel：反代到 127.0.0.1 会绕过基于来源 IP 的判断。


## [2.0.0] - 2026-12-01

### Added

- **安卓原生客户端**：替掉原来的 WebView 壳，Kotlin + RecyclerView 实现 QQ 风格群聊界面
  （自己右侧蓝气泡、agent 左侧白气泡带名字、居中时间/系统提示、成员抽屉）。
- **三端安装包**：Windows 单目录 exe（zip）、macOS 可双击 `.app`（tar.gz，附一键生成 dmg 的脚本）、安卓 APK。
- **桌面控制台窗口三级回退**：pywebview → Edge/Chrome 的无地址栏应用窗口 → 默认浏览器。
  应用窗口用独立 profile，关掉窗口进程就结束，不会出现关了窗口服务还在后台跑的情况。
- 面板新增「任务、成员绑定、配置、自检、日志」六个页签，数据接口只允许本机访问。
- 新增 `packaging/build_mac.py` 与 `server-win/build-dist.bat`，可重复产出安装包。

### Changed

- 服务端控制台 UI 换成 WorkBuddy 的设计语言（近黑主按钮 `#000000e6`、品牌青 `#00c29a`、发丝边框）。
- 项目拆成 `chatroom/`（唯一一份内核）+ `server-win/` + `server-mac/` + `android/`
  + `wecom-bridge/`，平台目录只保留入口、安装、自启和打包。
- 安卓构建链固定为 AGP 7.4.2 / Gradle 7.6.4 / JDK 17 / compileSdk 33。

### Fixed

- 面板自检把 doctor 的 `✗` 当成 `x` 统计，导致有错误也显示「必须修 0 项」。
- 给模块级工具函数起名 `note` 撞上 `dispatch()` 里的局部变量，触发 `UnboundLocalError`。
- 自测用的假 codex 是 `#!/bin/sh` 脚本，Windows 上报 `WinError 193`。
- CDP 首连抓到 Chrome 的 `about:blank`，标题校验读到空串还以为通过——改成跳过 `about:` 并按超时重探。
- 面板改配置时备份目录写在代码里，挪动目录后找不到——改到配置旁边。
- 安卓发消息失败会静默丢掉内容——现在把原文放回输入框；首次渲染也可能重复画两遍。
- 打包后首次运行用 `sys.executable` 去跑 `init_config.py`，等于把 exe 自己重启一遍——改成进程内调用。
- 打包后 `__file__` 指向 `_internal` 而不是 exe 目录，配置会写错地方——改用 `sys.executable` 定位。

[Unreleased]: https://github.com/Novice-01/Mul-Agent-Team/compare/v2.0.3...HEAD
[2.0.3]: https://github.com/Novice-01/Mul-Agent-Team/releases/tag/v2.0.3
[2.0.2]: https://github.com/Novice-01/Mul-Agent-Team/releases/tag/v2.0.2
[2.0.1]: https://github.com/Novice-01/Mul-Agent-Team/releases/tag/v2.0.1
[2.0.0]: https://github.com/Novice-01/Mul-Agent-Team/releases/tag/v2.0.0
