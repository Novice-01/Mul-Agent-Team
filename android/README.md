# Agent Room · 安卓客户端

原生 Kotlin 客户端。界面按 [t3code](https://github.com/pingdotgg/t3code) 聊天区重做：
没有头像和气泡，agent 说的话整宽铺开当正文读，自己发的右对齐一块浅灰；
过程步骤是 26dp 细行，点开才逐条、再点才出输出；跟随系统深色。

为什么不做成气泡：一条 agent 消息经常几百字带代码块，气泡左右各吃掉 12dp，
一屏里还会出现「消息块 + 步骤卡 + 代码块」三种边框互相打架。

上一版是个 WebView 壳，把网页版塞进 App 里。改成原生有两个原因：
一是键盘弹出时 WebView 的 `adjustResize` 在国产 ROM 上经常失灵，输入框被挡一半；
二是流式输出走 WebView 要过一层 JS，字数一多就卡。现在直接改 `TextView`。

**服务端一行没改**——网页版和这个 App 说的是同一套协议。

## 改完先跑一下静态检查

```bash
python3 android/check_ui.py
```

不用 SDK、几秒钟，查三件事：`<include android:id>` 有没有把被包含布局根节点的
id 覆盖掉（2.6.40/2.6.41 的选择题面板就是这么不显示的：`askPanelRoot` 在视图
树里没了，`findViewById` 拿到 null，APK 能编能装、一提问就崩）；Kotlin 里引用的
`R.id / R.string / R.color / R.drawable / R.layout` 是否真实存在；所有 XML 是否
合法。CI 的安卓作业会先跑它再编包。

## 和谁说话

| 用途 | 协议 |
|---|---|
| 拉历史 + 成员 | `GET /api/state`，`x-token` 头 |
| 发一句话 | `POST /api/send`，`x-token` 头 |
| 收推送 | `WS /ws?token=…`：`bootstrap` / `message` / `chunk` / `final` / `agents` |

WebSocket 只往下推，客户端不往上写。发消息走 HTTP——这样发失败能拿到明确的
状态码，而不是一个静默断开的 socket。

口令不进 URL（浏览器版是 `/index.html?token=`，原生没必要），只走请求头。

## 构建

需要的工具链（这台机器上装在 `C:\TSL\work_space\Tools`）：

- JDK 17 —— `jdk17\jdk-17.0.21.1+2`
- Android SDK —— `android-sdk`（platforms;android-33、build-tools;33.0.2、platform-tools）
- Gradle 7.6.4 —— `gradle-7.6.4`

```cmd
C:\TSL\work_space\Tools\build-apk.cmd assembleDebug
```

产物：`app\build\outputs\apk\debug\app-debug.apk`。

AGP 7.4.2 / Kotlin 1.8.22 / compileSdk 33 / minSdk 24。
AGP 8.x 强制 JDK 17 起（这没问题），但它还要求 `compileSdk 34` 与更高版本的
Gradle，为省事停在 7.4.2——自用工具不需要追版本。

想用 Android Studio：打开**这个目录**（`android/`，不是仓库根目录）。
`local.properties` 里的 `sdk.dir` 指向上面的 SDK，换机器要改这一行。

## 首次使用

1. 电脑上打开控制台（`server-win\AgentRoom.vbs` 或 `server-mac\start.sh`），
   确认 `config.json` 的 `auth.mode` 是 `tailscale` 或 `both`。
2. 概览 → 设备配对 → 生成 8 位配对码，卡片上同时显示服务端 tailnet 邮箱。
3. App 首次启动会让你：
   - 点「登录」完成应用内 Tailscale 认证（不用装官方 App）
   - **服务端 tailnet 邮箱**：填第 2 步显示的邮箱
   - 点「**发现服务端**」——App 在 tailnet 里按邮箱找到那台机器并自动填好地址，
     不用记 IP，也不需要域名或公网 IP
   - 填配对码，点「配对这台设备」
4. 保存后进群。设备令牌存进 Android Keystore，之后不用再配对。

设置页的「手动指定地址」收在高级区，只在自动发现不可用（例如旧包）时才用。

**检查更新**：设置页点「检查更新」手动查；App 在启动和切回前台时也会
按 24 小时节流自动查 GitHub Release。发现新版本后点「立即更新」，
App 自己把 APK 下到 `cache/updates`（带进度条、可取消），下完校验包名，
再用 `FileProvider` 交给系统安装器。GitHub 只是下载源，不需要手动开浏览器；
第一次装会引导你打开「安装未知应用」开关。

Tailscale 模式下 App 不发 `x-token`，WS 也不带 `token=` 参数。

## 签名密钥

所有安装包必须用同一把 key 签名，否则手机覆盖安装会被系统拒绝
（`INSTALL_FAILED_UPDATE_INCOMPATIBLE`，表现就是「请先卸载已安装版本」）。

- 本地：`android/agentroom.jks` + `android/keystore.properties`（都在 .gitignore 里，
  不进仓库）。`build.gradle.kts` 检测到就用它签 debug 和 release，没检测到才退回默认
  debug keystore。
- CI：从 `ANDROID_KEYSTORE_BASE64`（keystore 的 base64）和
  `ANDROID_KEYSTORE_PASSWORD` 两个 Secrets 还原；打出来的 APK 会校验证书指纹
  `66:3D:B8:2A:BD:B7:B0:BC:E2:B2:62:70:59:D6:E4:78:46:BD:0A:30:4B:E7:04:AF:95:44:05:92:78:53:F7:A5`，
  不对就直接失败。
- 换机器构建时把这两个文件拷过去，否则本地包和 CI 包互相盖不上。

**不装官方 App**：v2.0.2 起勾「应用内 Tailscale（不装官方 App）」，点「登录 / 重新登录」，
App 会弹浏览器做 Tailscale 认证，自己持有节点身份。节点跑在 App 进程里，
本地 127.0.0.1 代理接住 OkHttp 的 HTTP / WebSocket 流量。不占系统 VPN 槽位，
登录状态存在 `filesDir/tsnet`，重启不用重认证。APK 涨到约 21 MB（只打 arm64-v8a）。

Go 桥接代码在 `tsnetbridge/`，`build-aar.sh` / `build-aar.bat` 重新生成
`app/libs/tsnetbridge.aar`（构建产物，不进版本库）。

## 界面

| 位置 | 功能 |
|---|---|
| 顶栏左 | 群名 + 「N 人 · M 在线」 |
| 顶栏右 | 成员面板 / 服务器设置 |
| 左边「+」 | 展开快捷指令：交给 codex / workbuddy / antigravity / 全部、同意上一条 |
| 任意消息 | 长按复制整条内容 |
| 掉线横幅 | 断线时出现在顶部，点一下改地址 |

快捷指令只是往输入框塞前缀（`/c ` `/w ` `/a `），不替你点发送——发之前还能改。

## 三个刻意的取舍

1. **发失败要把话放回输入框**。`send()` 的失败回调里会检查输入框是否为空，
   空就把刚发的内容填回去。上一版 WebView 版是静默丢弃的，人以为发出去了。
2. **不本地回显消息**。服务端收到会立刻广播回来，本地再插一条就是两条。
   局域网里这个往返通常 10ms 内，肉眼看不到延迟。
3. **`chunk` 只改字**。用 payload 刷新，不动布局，流式输出不闪。

## 限制

1. **没有推送**。App 不在前台就收不到「任务完成」，回到前台重新连上会补拉。
   要真推送得接 FCM 或国内厂商通道，成本不小，暂时不做。
2. **明文 http**。服务端在局域网里是 `http://`，App 允许 cleartext（见
   `network_security_config.xml`）。口令要够长——同一 Wi-Fi 下能被抓包。
   要在外网用，走 `tailscale funnel` 拿到 `https://` 地址再填进来。
3. **不做离线缓存**。断网时显示横幅和错误说明，不显示旧消息。

## 为什么不给「打开控制台」入口

控制台（`/panel`）能改 `config.json`，里面的 `codex_cmd` 就是一条待执行的命令。
服务端把 `/api/panel/*` 锁死在 loopback 来源，手机走局域网 IP 一律 403。
这是设计，不是 bug——**控制台只能在服务端那台电脑上开**。

## 文件

```
android/
  settings.gradle.kts / build.gradle.kts   工程配置（AGP 7.4.2 / Kotlin 1.8.22）
  gradle/wrapper/gradle-wrapper.properties  Gradle 7.6.4
  local.properties                          sdk.dir（不进版本库）
  app/build.gradle.kts                      compileSdk 33 / minSdk 24
  app/src/main/AndroidManifest.xml          INTERNET + cleartext + 单 Activity
  app/src/main/java/com/agentroom/app/
    MainActivity.kt                         群聊页：收发、成员面板、设置、返回键
    ChatAdapter.kt                          四类行（时间/系统/我/别人）+ 流式刷新
    ServerConfig.kt                         地址/口令的存取与规范化
    net/Models.kt                           Msg / Agent / JSON 解析
    net/RoomClient.kt                       OkHttp：WS 收帧、HTTP 发消息、退避重连
  app/src/main/res/
    layout/activity_main.xml                顶栏 + 消息列表 + 快捷指令 + 输入栏 + 成员抽屉
    layout/item_msg_me.xml                  右对齐浅灰块（无头像）
    layout/item_msg_other.xml               名字 + 整宽正文（无气泡）
    layout/item_artifact.xml                产物卡片（卡片底 + 发丝线）
    layout/item_msg_system.xml  item_time.xml  item_member.xml
    layout/dialog_server.xml                地址/口令输入
    values/strings.xml  colors.xml  themes.xml  styles.xml
    drawable/bg_bubble_*.xml  bg_input.xml  bg_send.xml  bg_chip.xml  bg_panel.xml
    xml/network_security_config.xml         允许局域网明文 http
    drawable/ic_launcher_foreground.xml     图标（矢量）
    mipmap-anydpi*/ic_launcher.xml          自适应图标 + 8.0 以下的兜底
```

## 换图标

`res/drawable/ic_launcher_foreground.xml` 是纯矢量（一个对话气泡 + 三个点），
改颜色就改 `res/values/colors.xml` 里的 `ic_launcher_background`。
要换成图片，丢一套 `mipmap-*dpi/ic_launcher.png` 进去，再把 `mipmap-anydpi*/` 删掉。
