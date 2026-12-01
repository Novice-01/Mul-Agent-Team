# Agent Room · Windows 服务端

装三件事：**服务**（FastAPI + WebSocket + SQLite）、**桌面控制台**（原生窗口）、
**开机自启**（登录后无窗口跑着，手机随时能连）。

业务代码不在这里，在共享内核里：仓库中就是 `../chatroom`，打包后是 `./core`。
这个目录只放 Windows 这一层——安装、启动、自启、打包、数据目录。

## 装

```
双击 install.bat
```

它会做五件事：

1. 检查 Python 3.10+
2. 把内核同步到 `./core`（`sync-core.bat`，之后可以单独拷走这个目录）
3. 建 `.venv`
4. 装依赖（`core/requirements.txt` + 桌面窗口 `core/requirements-desktop.txt`，后者装不上也不影响）
5. 在 `%LOCALAPPDATA%\AgentRoom` 生成 `config.json`：**随机 32 位口令** + 探测空闲端口

## 用

| 做什么 | 怎么做 |
|---|---|
| 开控制台（无黑框） | 双击 `AgentRoom.vbs` |
| 开控制台（看日志） | 双击 `start.bat` |
| 只跑服务 | `start.bat --headless` |
| 自检 | `.venv\Scripts\python.exe core\doctor.py` |
| 开机自启 | `install-autostart.bat`（登录后 `--headless`，撤销用 `uninstall-autostart.bat`） |
| 打包成 exe | `build-exe.bat`（可选，产物 `dist\AgentRoom\AgentRoom.exe`） |

控制台打开后：

- **概览** 里能拿到本机地址、手机地址、口令
- **任务** 里批准被拦截的指令、重跑失败的、改派卡住的
- **会话绑定** 里一键把 WorkBuddy / Antigravity 切到 CDP 通道
- **配置** 改完保存即生效（端口除外）

## 数据在哪

```
%LOCALAPPDATA%\AgentRoom\
  config.json          口令、端口、成员绑定、驱动选择器
  chatroom.db          消息 / 任务 / 事件
  sessions_state.json  每个 agent 续的是哪个 thread
  work\                agent 干活的工作目录
  backups\             面板改配置前的自动备份（含口令，别外传）
```

**代码和数据分开**是这个目录存在的意义：升级只要替换程序目录，
配置和聊天记录原地不动。想换位置就设环境变量 `AGENTROOM_HOME`。

## 手机怎么连

服务默认监听 `0.0.0.0`，同一个 Wi-Fi 下手机直接访问
`http://<电脑内网IP>:8090/?token=<口令>` 就行。

要在外面也能连，用隧道（不占公网端口）：

```bat
tailscale funnel --bg 8090
```

拿到 `https://xxx.ts.net`，手机用这个地址 + 口令打开，加到主屏幕即可。
安卓端有专门的 App：`../android`。

## 文件

```
server-win/
  app.py                  入口：数据目录 + 服务托管 + 原生窗口
  install.bat             一键安装
  start.bat               带控制台启动（可加 --headless / --browser）
  AgentRoom.vbs           无控制台启动
  sync-core.bat           把 ../chatroom 复制成 ./core
  install-autostart.bat   开机自启（登录时 --headless）
  uninstall-autostart.bat 取消自启
  build-exe.bat           PyInstaller 打包（可选）
```

## 注意

1. **别把 `config.json` 和 `backups\` 发给别人**，里面有访问口令。
2. 服务监听 `0.0.0.0`，同一局域网内可见；口令短了等于没锁。
3. 杀毒软件可能拦 `pythonw.exe` 自启，加白名单即可。
4. 装到 `C:\Program Files` 需要管理员权限；普通用户放 `D:\AgentRoom` 更省事。
