# Tri-AI Hub — Gemini + ChatGPT + DeepSeek Harness (DSH) 本地三合一协同方案

一套开箱即用、零硬编码、零密钥泄露的 **Windows 本地多 AI 协同中枢**：将 **Gemini Web**、**ChatGPT Web** 与 **DeepSeek Harness (DSH)** 三方打通，实现：

1. **Gemini ↔ DSH 直连（MCP 桥接）**：通过 `gemini-pc-agent` 挂载 `dsh-as-mcp`，让 Gemini 直接向本地 DSH 会话派发代码/研究任务并读取状态与结果。
2. **Gemini ↔ ChatGPT 后台静默互唤（CDP + 共享信箱）**：通过独立隔离的后台隐藏 Chrome Profile（`bridge/chrome-profile`）与本地共享留言板（`mailbox/public_board.md`），在不占任务栏、不抢桌面焦点、不干扰日常浏览器的前提下完成双向唤醒与回信取回（Gemini 走信箱落盘，ChatGPT 走标签页 DOM 抓取后镜像回信箱）。
3. **一键刷新握手 & 后台自动探活（DSH 重启自愈）**：支持双击 `refresh-dsh-handshake.cmd` 手动刷新握手，也内置轻量后台看门狗 `scripts/dsh_watchdog.py`——每 15 秒无窗静默探测 DSH 端口状态、监听 PID 变化以及 `gemini-pc-agent` 日志里的 `[dsh-as-mcp] request failed` 报错，发现 DSH 重启或断链后自动静默刷新一次握手（内置 90 秒冷却防循环）。

---

## 架构总览

```text
                ┌──────────────────────────────┐
                │  Gemini Web (gemini.google)  │
                └──────────────┬───────────────┘
                               │ MCP (Tailscale / Tunnel)
                               ▼
                ┌──────────────────────────────┐
                │  gemini-pc-agent (PC Hub)    │◄── refresh-dsh-handshake.cmd
                └──────┬───────────────┬───────┘
          stdio MCP    │               │  CDP (127.0.0.1:9222, 后台隐藏)
                       ▼               ▼
        ┌──────────────────┐     ┌──────────────────────────────────┐
        │ DeepSeek Harness │     │ AI Bridge (独立 Chrome Profile)  │
        │  (DSH MCP :8790) │     │  ChatGPT Web  ◄──►  Gemini Web   │
        └────────┬─────────┘     └────────────────┬─────────────────┘
                 │                                │
                 └────────► mailbox/public_board.md ◄───────────────┘
                             (本地共享信箱，gitignored)
```

---

## 环境前提

- **Windows 10 / 11**（PowerShell 5.1+）
- **Python 3.10+**（用于创建 `.venv` 与运行 Playwright CDP 触发脚本）
- **Chrome 或 Edge**（用于后台隔离桥接浏览器）
- **Node.js** + **DeepSeek Harness (DSH)**（如需启用 DSH MCP 桥接）
- **`dsh-as-mcp`**（把本机 DSH 暴露成 MCP server，装法：`npm i -g dsh-as-mcp`）
- **[gemini-pc-agent](https://github.com/AmajinXLab/gemini-pc-agent)**（作为 Gemini Web 连接本机的 MCP Hub）

---

## 三步快速上手（Pull 下来直接用）

### 第 1 步：克隆并一键初始化

```powershell
git clone https://github.com/Sanae-Official/tri-ai-hub.git
cd tri-ai-hub
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 -AgentDir "你的\gemini-pc-agent\路径" -ApplyDshMcp
```

`setup.ps1` 会自动完成：
- 创建独立 `.venv` 并安装 `playwright`；
- 从模板生成本地配置文件 `config.local.json` 与 `bridge\bridge_config.json`（已加入 `.gitignore`，不会污染仓库）；
- 初始化本地共享信箱 `mailbox\public_board.md`；
- 自动探测本机 `node.exe` 与 `dsh-as-mcp` 的 `mcp-stdio.mjs`（依次查找每个 `~\.dsh\profiles\*\node_modules`、全局 npm root、`%APPDATA%\npm`）生成 `dsh-mcp\mcp_servers.json`（加 `-ApplyDshMcp` 会自动备份并同步到 `gemini-pc-agent`）。若装在了非常规位置，用 `-DshMcpScript "你的\mcp-stdio.mjs"` 或环境变量 `DSH_AS_MCP_STDIO` 指定；
- 如需开机静默自启桥接浏览器，追加 `-InstallAutoStart` 参数即可。

### 第 2 步：首次登录桥接浏览器并固化对话页

```powershell
# 1. 可见模式启动独立桥接浏览器，登录 ChatGPT 与 Gemini，并打开你想长期协作的对话页
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge\bridge_ctl.ps1 -Action start -Visible

# 2. 登录完成后，把当前已打开的对话 URL 保存进本地 bridge_config.json
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge\bridge_ctl.ps1 -Action save-tabs

# 3. 藏回后台（从此不占任务栏、不抢焦点）
.\bridge\hide_bridge.bat
```

### 第 3 步：验证联通性

```powershell
# 检查桥接浏览器状态与已识别的 AI 标签页
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge\bridge_ctl.ps1 -Action status

# 后台静默写入信箱并触发 ChatGPT 读取回复（最多等待 60 秒）
.\.venv\Scripts\python.exe .\bridge\poke.py poke `
  --target chatgpt `
  --sender Gemini `
  --mailbox-subject "联调测试" `
  --mailbox-body "你好，收到请回复 OK。" `
  --wait-reply-sec 60
```

> `--host` / `--port` 放在子命令前面或后面都可以（`poke.py poke --port 9333 ...` 和
> `poke.py --port 9333 poke ...` 等价）；不写时读 `bridge/bridge_config.json` 的 `port`。

### 回信从哪来（很重要）

> 选择器会随站点改版失效：ChatGPT 2026-12 之后的 DOM 用
> `[data-transcript-key^="assistant-message"]`（旧的 `data-message-author-role` 已经没了），
> `poke.py` 里两条都留着，取文案时会把 `h4` 表头和 `aria-hidden` 节点剥掉。

网页版 ≠ API，两家能做的事不一样：

| 目标 | 能写本地信箱？ | `poke.py` 怎么拿回信 |
|---|---|---|
| **Gemini** | ✅ 通过 `gemini-pc-agent` 的 MCP 文件工具写 `mailbox/public_board.md` | 读信箱新块 |
| **ChatGPT** | ❌ 完全没有本地文件能力 | 直接从标签页 DOM 抓最后一条 assistant 消息，并默认镜像写入信箱留痕 |

- `--reply-mode auto`（默认）：两边同时看，**谁先到算谁**，结果里的 `reply_source` 会标明 `mailbox` 还是 `page`
- `--reply-mode mailbox`：只认信箱（Gemini 那条路）
- `--reply-mode page`：只认 DOM（ChatGPT 必须用这个思路；`auto` 会自动落到它）
- `--no-record-page-reply`：抓到的 DOM 回信不再镜像写入信箱

抓 DOM 的判定条件：出现**新的** assistant 消息（消息数量增加，或最后一条文本变化），连续两次读到同样内容，且「停止生成」按钮消失。

发送前还会回读输入框：`insert_text` 被吞掉、发送按钮仍为 disabled 时直接返回 `ok: false` + 原因，不再假装成功。

### 并发与自愈

- **信箱写入加锁**：追加消息前会独占创建 `mailbox/public_board.md.lock`，最多等 8 秒；超过 30 秒的锁视为崩溃残留并自动回收。两个进程同时写也不会把消息块写串。
- **看门狗不再打断进行中的会话**：DSH 端口 PID 变化后不会立刻重启 `gemini-pc-agent`，而是先看 agent 日志最近 `dsh_watchdog_quiet_sec`（默认 20 秒）内有没有活动；有活动就挂起重启，最多延后 `dsh_watchdog_max_defer_sec`（默认 300 秒），期间每轮复查，空闲了再动手。两个值都能在 `config.json` 里改。
- **优雅关闭**：`bridge_ctl.ps1 -Action stop` 先发 CDP `Browser.close`（不是 `browser.close()`——那只是断开连接，Chrome 还活着），等 10 秒，进程还在才强杀，最后清理残留 `SingletonLock`。

---

## 日常常用操作

| 场景 | 操作 |
|---|---|
| DSH 重启后手动刷新握手 | 双击根目录 **`refresh-dsh-handshake.cmd`** |
| 开启 / 卸载 DSH 后台自动探活自愈 | `powershell -File .\scripts\install-dsh-watchdog-autostart.ps1 -StartNow`（卸载加 `-Uninstall`） |
| 单次检查 DSH 与 PC Agent 连通状态 | `python .\scripts\dsh_watchdog.py --once` |
| 桥接浏览器卡住 / 断连 | 双击 **`bridge\reset_bridge.bat`** |
| 彻底关闭桥接浏览器（先走 CDP 优雅关闭，失败才强杀 + 清理残留锁文件） | `powershell -File .\bridge\bridge_ctl.ps1 -Action stop` |
| 刷新桥接为全新对话并回收旧 Chrome 内存（手动换房间） | 双击 **`bridge\rotate_bridge.bat`**（或 `powershell -File .\bridge\bridge_ctl.ps1 -Action rotate`） |
| 开启 / 卸载每 8 小时定时回收 Chrome 内存（保留当前对话不换房间） | `powershell -File .\bridge\install-rotate-task.ps1 -Hours 8 -RunNow`（如需强制换新对话加 `-FreshConversations`；卸载加 `-Uninstall`） |
| 需要重新登录或切换对话页 | 双击 **`bridge\show_bridge.bat`** → 操作完双击 **`bridge\hide_bridge.bat`** |
| 切换新对话后更新默认打开的 URL | `powershell -File .\bridge\bridge_ctl.ps1 -Action save-tabs` |
| 安装 / 卸载桥接浏览器开机自启 | `powershell -File .\bridge\install-autostart.ps1`（卸载加 `-Uninstall`） |

---

## 安全与隐私说明

- 所有运行期敏感文件均已列入 `.gitignore`：`bridge/chrome-profile/`（浏览器 Cookie/登录态）、`config.local.json`、`bridge/bridge_config.json`（个人对话链接）、`dsh-mcp/mcp_servers.json`、`mailbox/public_board.md`（个人聊天记录）。
- `bridge/bridge_ctl.ps1` 仅精确匹配本仓库 `bridge\chrome-profile` 进程，绝不误杀你的日常浏览器。
- `refresh-dsh-handshake.cmd` 全程纯 ASCII，避免 Windows 控制台 GBK/UTF-8 编码错乱。
- **使用前提请先看清**：本方案不调用任何官方 API，而是用 CDP 驱动你**已登录**的 ChatGPT / Gemini 网页会话。两家服务条款对自动化访问各有约束，账号风控与合规风险由使用者自行判断和承担；介意的话请改用官方 API 串联。
