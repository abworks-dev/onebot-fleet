# OneBot Fleet 文档

[中文首页](../README.md) · [English](../README.en.md) · [v0.8.0 发布文件](https://github.com/abworks-dev/onebot-fleet/releases/tag/v0.8.0)

## 从哪里开始

| 目标 | 先读 | 接下来 |
| --- | --- | --- |
| 在 Windows 上使用 Orca 侧栏 | [安装、扫码与首次回复](install-orca.md) | [运行保护与排障](install-orca.md#6-运行保护与排障) |
| 让本机多个应用共享 OneBot 连接 | [开发环境](development.md) · [独立网关](gateway.md) | [Orca Bot](orca-bot.md) · [Alma 回环中继](alma.md) |
| 在宿主内管理连接 | [AstrBot 原生平台](astrbot.md) · [Hermes 独立 profile](development.md#hermes) | [权限](permissions.md) · [环境变量与状态文件](variables.md) |

同一个账号池只能由一个进程持有 OneBot 连接。选择独立网关时，应用通过各自的路由接入。选择嵌入式宿主时，先确认没有其他进程接管同一批账号。

## 部署与排障

- **配置网关。** 使用 [Windows](../examples/gateway-v08.json) 或 [Linux / macOS](../examples/posix/gateway-v08.json) 示例，核对[凭据变量名](../examples/gateway-v08.env.example)。真实配置应保存在仓库外。
- **定位消息丢失或重复。** 先看[消息流转](flows.md)与[网关回执](gateway.md)，再查[账号准入](account-lifecycle.md)和[限流、止损与恢复](resilience.md)。结果不明确时保留原有账本。
- **管理账号。** [客户端与 NapCat 运维](qq-account-operations.md)涵盖登录和日常维护。[资料来源与适用版本](qq-account-sources.md)记录各项经验的验证范围。
- **处理后台任务。** [自动化权限边界](automation.md)说明 Agent 可执行的操作。[后台发布](cron.md)介绍独立授权、稳定发布标识和回执核对。

## 开发与验证

[架构与可靠性](architecture.md) · [源码安装与测试](development.md) · [测试范围与历史记录](tests.md) · [构建 Orca 插件](../tools/orca_installer/README.md)

历史记录按版本阅读。离线联调使用模拟账户，真实账号和客户端的行为需要在目标环境单独验证。
