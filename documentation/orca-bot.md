# OneBot Fleet v0.8 · Orca Bot 适配器

Orca Bot 适配器通过 `onebot_fleet.gateway_client.GatewayClient` 订阅本机 `onebot-fleet-gateway` 的独立应用路由，再调用本机 Orca 公开 JSON CLI（固定 `--environment local --json`）完成纯文本双向对话。唯有 `FleetCore` 持有 OneBot 连接与投递账本；适配器仅维护自身的本地会话关联与任务状态。

本文适用于自行运行网关的开发者。使用 Orca 桌面侧栏，请看[图文安装教程](install-orca.md)。两种入口不可对同一账号重复接管。

## 启动前校验与运行

1. 复制配套 v0.8 多应用示例 [examples/orca-bot-v08.json](../examples/orca-bot-v08.json)（与 [examples/gateway-v08.json](../examples/gateway-v08.json) 的 `orca` / `DEMO_ORCA` 与用户路由开箱一致；单应用旧示例仍保留在 [examples/orca-bot.json](../examples/orca-bot.json) 对应 `examples/gateway.json`），替换本机绝对 `state_path`、本机 `executable`、允许用户与显式 Bot 策略。默认 `"enabled": false`。
2. 仅向进程环境注入 [examples/orca-bot-v08.env.example](../examples/orca-bot-v08.env.example)（或旧示例对应的 [examples/orca-bot.env.example](../examples/orca-bot.env.example)）中的独立 Gateway 应用令牌；不向子进程透传 Gateway 令牌或环境级 `ORCA_*` 覆写变量。
3. 先离线校验，再在显式启用后启动（安装发行包后可用 `onebot-fleet-orca-bot`）：

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -B -m onebot_fleet.orca_bot validate --config C:\pool\orca-bot.json
.\.venv\Scripts\python.exe -B -m onebot_fleet.cli orca-bot serve --config C:\pool\orca-bot.json
```

`validate` 只校验配置结构、路径安全与环境凭据格式，不创建数据库、不启动子进程、不联网。`serve` 获取 `<state_path>.lock` 独占锁，打开 SQLite WAL+FULL 关联库并连往本机 `127.0.0.1` Gateway。

## 安全与隔离边界

- **默认关闭与静态白名单：** `enabled` 默认 `false`；仅允许配置内静态声明的 `project`/`role`/`chat_type`/`users`/`group` 与目标 Bot。群聊必须显式指定 `dedicated_low_privilege` 策略的专用低权限 Bot，且要求结构化 `@`。拒绝 `/`、`!` 前缀命令、空消息、超过 4000 字、`\x00` 与 `[CQ:`。
- **固定本机 CLI 契约：** 仅调用 `bot list`、`worktree ps`、`bot chats`、`agent launch --surface chat`、`agent show`、`agent send`、`agent wait`、`agent read`；无 shell 拼接，固定超时与进程树清理，错误输出脱敏。
- **严防串台：** 按 `(app, workspace, bot, session)` 隔离持久聊天映射；创建与复用前核验 `botHome`、`hostId=local`、非主页会话、非自身会话、非 `bot-group-member-*`；`agent wait` 须 `done` + `own` + `success` 才读取；`agent read` 校验唯一本轮用户输入和唯一标记首行。`shared`、`fenced`、`refused`、`unproven`、过期、撤权均不误投。
- **保守恢复与回退：** 先写本地 SQLite 关联再向 Gateway ACK；回复使用确定性 `reply_id(event_id)`，响应丢失仅查原 `reply_id`。崩溃或重启时将未结束的 `active`/`launching`/`sending`/`waiting` 置为 `uncertain` 并隔离该会话（`blocked`），禁止自动重做。
- **回退步骤：** 直接停止 `onebot-fleet-orca-bot` 进程，并将配置中 `enabled` 设回 `false`（或在网关配置中撤回对应 `orca` 应用路由），保留 `orca-bot.sqlite3` 以便核查 `uncertain` 记录；不影响 `onebot-fleet-gateway` 或既有 Hermes/AstrBot 状态。
