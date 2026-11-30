# 企业微信 → 本机 agent 桥

手机在企业微信里发一句话，家里那台电脑上的 Codex / WorkBuddy 开始干活，结果推回微信群。

## 为什么这样设计

- **收指令**走自建应用回调（企业微信把消息 POST 到你的服务器）。
- **发结果**走群机器人 webhook。
- 关键：自建应用调用「发消息」接口必须配**企业可信 IP**，家宽 IP 天天变，一定会失效；
  群机器人 webhook **不需要可信 IP**，所以发结果走这条路，省掉最麻烦的一环。
- 回调要求 5 秒内响应，所以收到消息立刻回 `success`，真正执行丢后台线程，结果另行推送。

## 目录

```
wecom-bridge/
  app.py              HTTP 服务：验签、解密、分派、推送
  wxwork.py           企业微信 AES 解密 + 群机器人推送
  agents.py           Codex 执行 / WorkBuddy 信箱
  config.example.json 配置模板
  start.bat           双击启动
  test_push.py        只测「能不能推到群」
```

## 一次性准备

### 1. 企业微信后台

1. 注册企业微信（个人也能建，未认证即可用自建应用）。
2. **我的企业 → 企业信息**：记下 **企业ID**（`ww...`）。
3. **应用管理 → 自建 → 创建应用**：记下 **AgentId** 和 **Secret**。
4. 进这个应用 → **接收消息 → 设置API接收**：
   - URL：先空着（等隧道起来再填）
   - Token：自己编一个，例如 `mybridge2026`
   - EncodingAESKey：点「随机获取」，记下来（43 位）
5. **建一个群**（把你自己拉进去）→ 群设置 → **群机器人 → 添加** → 复制 Webhook 地址。

### 2. 把这套文件放到工作电脑

建议放 `C:\tools\wecom-bridge\`，然后：

```bat
cd C:\tools\wecom-bridge
pip install -r requirements.txt
copy config.example.json config.json
```

填 `config.json`：

| 字段 | 填什么 |
|---|---|
| `corp_id` | 企业ID |
| `agent_id` | 应用 AgentId |
| `token` | 第 4 步的 Token |
| `encoding_aes_key` | 第 4 步的 EncodingAESKey |
| `webhook_url` | 群机器人 Webhook |
| `allow_users` | 你自己的 UserID（**必须填**，否则谁都能遥控你的电脑） |
| `workdir` | agent 干活的目录 |
| `codex_cmd` | Codex 的启动命令，默认 `["codex","exec","{prompt}"]` |

> 查自己的 UserID：企业微信管理后台 → 通讯录 → 点开自己 → 账号。

### 3. 把本地服务暴露成 HTTPS（回调必需）

企业微信的回调 URL 必须是公网可访问的 https。两种选一个：

**A. Tailscale Funnel（推荐，域名固定、免费、不用备案）**

```bat
tailscale up
tailscale funnel --bg 8080
tailscale funnel status
```

拿到 `https://你的机器名.xxx.ts.net` 这样的地址。

**B. Cloudflare Tunnel（有自己域名时）**

```bat
cloudflared tunnel login
cloudflared tunnel create wecom
cloudflared tunnel route dns wecom wecom.你的域名.com
cloudflared tunnel run --url http://localhost:8080 wecom
```

注意：`cloudflared tunnel --url ...` 的临时域名**每次重启都变**，回调会失效，别用临时模式。

### 4. 启动并回填回调地址

```bat
start.bat
```

看到 `服务已启动` 后，回到企业微信后台，把回调 URL 填成：

```
https://你的地址/wecom/callback
```

点保存。企业微信会立刻发一次 GET 校验，服务端日志里出现「回调地址校验通过」就成功了。

### 5. 自启

`Win+R` → `shell:startup` → 把 `start.bat` 的快捷方式丢进去。隧道那条命令也做成快捷方式一起放。

## 手机怎么用

企业微信 → **工作台 → 你的应用** → 发消息：

| 你发 | 发生什么 |
|---|---|
| `帮我把 utils.py 里的循环改成向量化` | 交给默认 agent（Codex），跑完推结果到群 |
| `/c 跑一遍 pytest 并总结失败原因` | 指定 Codex |
| `/w 整理一下 docs 目录的标题层级` | 投递给 WorkBuddy，1 分钟内领取 |
| `/s` | 看最近几条结果 |
| `/h` | 帮助 |

## WorkBuddy 那一环

WorkBuddy 没有「执行一条指令」的对外接口，所以用**定时自动化轮询信箱**接进来。在**家里那台电脑**的 WorkBuddy 里新建一个自动化，周期设为每分钟，prompt 用：

```
检查 C:\work\team\inbox 下所有 .json 文件。
对每个 status=pending 的任务：读取 prompt 字段，完成它，然后把结果写成
C:\work\team\outbox\<同一个 id>.json，内容为 {"id": "...", "result": "..."}。
写完把原文件 status 改成 done，或直接删除。没有新文件就什么都不做。
```

这样手机上发 `/w ...`，最多 1 分钟后 WorkBuddy 就会动手，结果自动推回群。

## 安全

这套东西等于**把电脑的执行权限挂到公网**，四条底线：

1. `allow_users` 必须填，只放你自己的 UserID。
2. 默认只跑只读任务；要删文件、改系统配置这类，先在群里确认再发。
3. `workdir` 指到一个专用目录，别指 `C:\`。
4. `bridge.log` 会记录每条指令，出问题先看它。

## 排错

| 现象 | 原因 |
|---|---|
| 后台保存回调报「请求URL超时」 | 隧道没起来，或服务没监听 8080 |
| 日志有「签名校验失败」 | Token 或 EncodingAESKey 填错，注意 AESKey 是 43 位 |
| 消息收到了但群里没反应 | webhook_url 错，或群机器人被移除 |
| Codex 回「未找到」 | `codex` 不在 PATH，把 `codex_cmd` 第一个元素改成绝对路径，如 `["C:\\Users\\你\\AppData\\Roaming\\npm\\codex.cmd","exec","{prompt}"]` |
