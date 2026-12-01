# Agent Room · macOS 服务端

装三件事：**服务**（FastAPI + WebSocket + SQLite）、**桌面控制台**（原生窗口）、
**开机自启**（launchd，登录后后台跑着，手机随时能连）。

业务代码不在这里，在共享内核里：仓库中就是 `../chatroom`，打包后是 `./core`。
这个目录只放 macOS 这一层——安装、启动、.app 打包、launchd 自启、数据目录。

## 装

```bash
./install.sh
```

五步：检查 Python 3.10+ → 同步内核到 `./core` → 建 `.venv` → 装依赖 →
在 `~/Library/Application Support/AgentRoom` 生成 `config.json`（随机 32 位口令 + 探测端口）。

## 用

| 做什么 | 怎么做 |
|---|---|
| 开控制台 | `./start.sh`，或先 `./build-app.sh` 再双击 `AgentRoom.app` |
| 只跑服务 | `./start.sh --headless` |
| 用浏览器开 | `./start.sh --browser` |
| 自检 | `.venv/bin/python core/doctor.py` |
| 开机自启 | `./install-autostart.sh`（撤销 `./uninstall-autostart.sh`） |

控制台打开后：概览看地址和口令，任务里批准 / 重跑 / 改派，
会话绑定里一键把 WorkBuddy / Antigravity 切到 CDP 通道。

## 数据在哪

```
~/Library/Application Support/AgentRoom/
  config.json          口令、端口、成员绑定、驱动选择器
  chatroom.db          消息 / 任务 / 事件
  sessions_state.json  每个 agent 续的是哪个 thread
  work/                agent 干活的工作目录
  backups/             面板改配置前的自动备份（含口令，别外传）
```

**代码和数据分开**：升级只替换程序目录，配置和聊天记录原地不动。
要换位置就设 `AGENTROOM_HOME`。

## 打包成 .app

```bash
./build-app.sh
```

生成 `AgentRoom.app`，双击就能开。它记录的是**当前目录的绝对路径**、
用的是本目录的 `.venv`——所以它是本机快捷方式，挪目录后要重新 build。
日志在 `~/Library/Logs/AgentRoom.log`。

要分发给别人，用 PyInstaller：

```bash
./sync-core.sh
.venv/bin/python -m pip install pyinstaller
.venv/bin/python -m PyInstaller --noconfirm --clean --windowed \
  --name "Agent Room" --add-data "core:core" app.py
```

产物在 `dist/Agent Room.app`，配置仍然落在 `~/Library/Application Support/AgentRoom`。

## 手机怎么连

同一 Wi-Fi：`http://<Mac 内网 IP>:8090/?token=<口令>`。
外网用隧道，不占公网端口：

```bash
tailscale funnel --bg 8090
```

安卓端有专门 App：`../android`。

## 文件

```
server-mac/
  app.py                  入口：数据目录 + 服务托管 + 原生窗口
  install.sh              一键安装
  start.sh                启动（可加 --headless / --browser）
  sync-core.sh            把 ../chatroom 复制成 ./core
  build-app.sh            打 AgentRoom.app
  install-autostart.sh    launchd 开机自启（--headless）
  uninstall-autostart.sh  取消自启
```

## 注意

1. **首次打开 .app 若被拦**：右键 → 打开。已经 `xattr -cr` 过，正常不会再拦。
2. **别把 `config.json` 和 `backups/` 发给别人**，里面有访问口令。
3. macOS 15 起，后台常驻程序可能在「系统设置 → 通用 → 登录项」里需要你允许。
4. 控制 Antigravity / WorkBuddy 需要它们带 `--remote-debugging-port` 启动，
   面板「会话绑定 → 一键接管」会帮你重启并配好。
