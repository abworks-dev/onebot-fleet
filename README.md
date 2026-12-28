<!-- readme-banner:start -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner/banner.dark.still.png">
  <img alt="OneBot Fleet" src="assets/banner/banner.light.still.png" width="960">
</picture>
<!-- readme-banner:end -->

[简体中文](README.md) | [English](README.en.md)

# OneBot Fleet

OneBot Fleet 是一个本地 OneBot 11 消息网关。它按联系人和群成员的授权规则，把消息交给指定的应用。在 Orca 侧栏就能连接 Bot、管理访问权限、查看发送回执。

**[下载 Orca 插件](https://github.com/abworks-dev/onebot-fleet/releases/download/v0.8.0/OneBot-Fleet-Orca-v0.8.0-win-x64.zip)** · [图文安装](documentation/install-orca.md) · [SHA-256](https://github.com/abworks-dev/onebot-fleet/releases/download/v0.8.0/OneBot-Fleet-Orca-v0.8.0-win-x64.sha256) · [v0.8.0](https://github.com/abworks-dev/onebot-fleet/releases/tag/v0.8.0)

已有 OneBot 服务，想让多个应用共享连接？直接看[独立网关](#独立网关)。同一批账号只运行一个连接管理进程，避免桌面插件、独立网关和嵌入式适配器重复接管。

## 用 Orca 收到第一条回复

准备 Windows x64、Orca 1.4.323 或更高版本、至少 900 MB 空间和一个可对话的本地 Bot。管理员和机器人需要使用两个不同的账号，分别用于发起对话和接收消息。安装器自带独立的 Python 环境，无需预装 Python 或 Node.js。

1. **安装插件。** 解压 ZIP，在 Orca 的插件管理中选择包含 `orca-plugin.json` 的 `onebot-fleet` 文件夹。
2. **准备环境。** 打开右侧的 **OneBot Fleet**，设置管理员，核对组件来源和工作进程权限，再准备本机环境。
3. **添加账号。** 点击 **添加账号**，按提示设置机器人账号，选择 **创建并启动**，在对应的手机客户端扫码确认。
4. **连接 Bot。** 等账号就绪，在 **连接到 Bot** 中选定目标，点击 **保存设置 → 启动桥接**。

以管理员身份向机器人发送一条私聊消息，例如「你好」。手机应只收到一条回复，面板上的回执计数应增加。若没有回复，先查[账号状态、授权和 Bot 绑定](documentation/install-orca.md#6-运行保护与排障)。

> [!IMPORTANT]
> 本机工作进程以当前 Windows 用户的权限运行。NapCat 是第三方软件，可使用匹配的本地程序或离线包。联网下载 v4.18.42 社区归档需要单独同意。安装器会校验 SHA-256，校验值不能替代官方签名。请先阅读[来源、权限与离线安装说明](documentation/install-orca.md#安装前准备)，确认平台允许所选接入方式和自动回复。未经授权使用可能导致账号受限。

## 管理账号和授权

<table>
<tr>
<th width="26%">账号与桥接</th>
<th width="41%">私聊与群聊授权</th>
<th width="33%">群成员与会话</th>
</tr>
<tr>
<td valign="top"><a href="assets/panel/pool.png"><img src="assets/panel/pool.png" alt="三个模拟账号在线，桥接已连接到个人助手" width="100%"></a></td>
<td valign="top"><a href="assets/panel/access.png"><img src="assets/panel/access.png" alt="分别授权私聊联系人和读书小组" width="100%"></a></td>
<td valign="top"><a href="assets/panel/group.png"><img src="assets/panel/group.png" alt="读书小组绑定专用 Bot，只允许一位成员提问，按成员隔离会话" width="100%"></a></td>
</tr>
</table>

面板示意图使用离线模拟数据，账号和群组标识已用别名替代，部分字段名已简化。读书小组使用专用 Bot，只有获准的成员能通过 @ 触发回复。

| 想做什么 | 在 Orca 中操作 |
| --- | --- |
| 允许好友私聊 | 初始只允许管理员。进入 **授权管理 → 授权联系人**，按名称查找好友并授权 |
| 开放一个群 | 选择 **授权群**，指定群、低权限 Bot 和成员。只有名单内成员真正 @ 接入账号才会触发 |
| 切换上下文 | 私聊可延续同一联系人的会话或每条新建。群聊可按成员隔离或群内共享 |
| 修改端口或处理掉线 | 编辑已有端口前先停桥接和对应实例。**运行保护** 可设置自动恢复和桌面提醒，重新扫码需本人确认 |

## 独立网关

已有 OneBot 11 正向 WebSocket 服务时，可以让 Orca Bot 和 Alma 订阅同一个网关的不同路由。示例把一位联系人的私聊交给 Orca，另一位联系人的私聊和指定群中获准的 @ 消息交给 Alma。没有匹配规则或最高优先级出现并列时，网关拒绝分发。

在源码根目录使用 Python 3.12–3.14 和 [uv](https://docs.astral.sh/uv/) 查看可用命令。以下步骤不会启动网关或登录任何账号。

```sh
uv sync --frozen --extra dev
uv run --frozen python -m onebot_fleet.gateway --help
```

选择 [Windows 示例](examples/gateway-v08.json) 或 [Linux / macOS 示例](examples/posix/gateway-v08.json)，在仓库外填写状态路径、账号和路由，按[变量清单](examples/gateway-v08.env.example)分别注入凭据。先按[网关说明](documentation/gateway.md)运行 `validate`，再决定是否启动 `serve`。

| 接入方式 | 谁管理 OneBot 连接 | 文档 |
| --- | --- | --- |
| Orca 桌面插件 | 插件管理本机网关 | [安装与排障](documentation/install-orca.md) |
| Orca Bot CLI、Alma | 独立网关，各应用使用自己的授权。两种适配器已做离线联调 | [Orca Bot](documentation/orca-bot.md) · [Alma](documentation/alma.md) |
| AstrBot | 原生平台适配器内嵌 FleetCore | [生成插件](documentation/development.md#astrbot) · [平台配置](documentation/astrbot.md) |
| Hermes | 独立 profile 内的兼容插件 | [源码部署](documentation/development.md#hermes) |

## 消息和数据边界

- **只处理结构化纯文本。** 通用网关不处理图片、语音和文件。收信账号离线后，其他账号不会替它回复私聊。
- **先核对，再决定是否重发。** `sent` 和 `message_id` 表示 OneBot 接口已确认，无法据此判断对方已读。结果为 `uncertain` 时不自动补发。同一人同一秒在同一会话发送的相同文本可能被合并。
- **区分本地记录和模型调用。** 登录状态、授权和投递账本保存在本机。获准的消息会交给所选 Bot，它使用的模型可能在外部。分享截图前请遮住账号、群组标识和登录二维码。不要公开令牌、日志、真实配置或数据库。

## 开发与许可

[文档索引](documentation/README.md) · [源码安装与测试](documentation/development.md) · [架构与可靠性](documentation/architecture.md) · [构建 Orca 插件](tools/orca_installer/README.md)

项目代码采用 [MIT 许可](LICENSE)。外部软件与依赖适用各自的许可，详见[第三方说明](THIRD_PARTY_NOTICES.md)。
