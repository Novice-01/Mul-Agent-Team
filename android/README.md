# Agent Room · 安卓客户端

一个 WebView 壳：把服务端下发的手机端页面装进 App，替它解决三件浏览器做不好的事——
**记住地址和口令、局域网明文 http、返回键/下拉刷新**。

界面不重写。手机端那套 QQ 群聊（气泡、@ 定向派活、成员面板、流式输出）已经在
浏览器里跑通了，重写一遍等于同一份交互维护两处，细节必然对不上。

## 构建

用 Android Studio 打开**这个目录**（`android/`，不是仓库根目录），等 Gradle 同步完，
点 Run 即可。首次打开会提示补 Gradle wrapper，点同意（仓库里只带了
`gradle-wrapper.properties`，没有 `gradle-wrapper.jar`）。

命令行：

```bash
cd android
gradle wrapper            # 只跑一次，生成 gradlew
./gradlew assembleDebug   # 产物 app/build/outputs/apk/debug/app-debug.apk
```

要求：JDK 17、Android SDK Platform 34。

## 首次使用

1. 在电脑上打开控制台（`server-win\AgentRoom.vbs` 或 `server-mac\start.sh`）
2. 概览 → 访问口令 → 复制
3. 手机 App 首次启动会让你填：
   - **服务器地址**：`192.168.1.5:8090`（协议可以省略，会自动补 `http://`）
   - **访问口令**：粘贴上一步复制的
4. 保存后直接进群

换地址 / 换口令：右上角菜单 → 服务器设置。

## 能做什么

| 操作 | 说明 |
|---|---|
| 发消息 | 和手机浏览器完全一致，Enter 发送、Shift+Enter 换行 |
| @ 定向派活 | 点「@ 提及」选成员，自动转成 `/c` `/w` `/a` |
| 看谁在干活 | 右上角 ☰ 打开成员面板，含绑定的会话名 |
| 下拉刷新 | 重新拉一遍房间状态 |
| 返回键 | 先在页面内后退，退到头再退出 App |
| 外链 | 非服务端域名的链接交给系统浏览器 |

## 为什么不给「打开控制台」入口

控制台（`/panel`）能改 `config.json`，而里面的 `codex_cmd` 就是一条待执行的命令。
所以服务端把 `/api/panel/*` 锁死在 loopback 来源，手机走 `100.x` / 局域网 IP 一律 403。
这是设计，不是 bug——**控制台只能在服务端那台电脑上开**。

## 限制

1. **没有推送**。App 不在前台就收不到「任务完成」，回到前台会补拉消息。
   要真推送得接 FCM 或国内厂商通道，成本不小，暂时不做。
2. **明文 http**。服务端在局域网里是 `http://`，App 允许 cleartext（见
   `network_security_config.xml`）。所以口令必须够长——同一 Wi-Fi 下能被抓包。
   要在外网用，走 `tailscale funnel` 拿到 `https://` 地址再填进来。
3. **不做离线缓存**。断网时显示错误页，不显示旧消息。

## 文件

```
android/
  settings.gradle.kts / build.gradle.kts   工程配置（AGP 8.5.2 / Kotlin 1.9.24）
  gradle/wrapper/gradle-wrapper.properties  Gradle 8.7
  app/build.gradle.kts                     compileSdk 34 / minSdk 24
  app/src/main/AndroidManifest.xml         INTERNET + cleartext + 单 Activity
  app/src/main/java/com/agentroom/app/
    MainActivity.kt                        WebView、菜单、设置弹窗、返回键
    ServerConfig.kt                        地址/口令的存取与规范化
  app/src/main/res/
    layout/activity_main.xml               Toolbar + 下拉刷新 + WebView + 错误页
    layout/dialog_server.xml               地址/口令输入
    menu/main_menu.xml                     刷新 / 复制地址 / 服务器设置
    values/strings.xml  colors.xml  themes.xml
    xml/network_security_config.xml        允许局域网明文 http
    drawable/ic_launcher_foreground.xml    图标（矢量）
    mipmap-anydpi*/ic_launcher.xml         自适应图标 + 8.0 以下的兜底
```

## 换图标

`res/drawable/ic_launcher_foreground.xml` 是纯矢量（一个对话气泡 + 三个点），
改颜色就改 `res/values/colors.xml` 里的 `ic_launcher_background`。
要换成图片，丢一套 `mipmap-*dpi/ic_launcher.png` 进去，再把 `mipmap-anydpi*/` 删掉。
