<div align="center">
  <h1>OneBot Fleet</h1>
  <p><strong>在 Orca 里管理多个个人 QQ，让收到消息的账号把 Bot 的回答发回去。</strong></p>
  <p>
    <a href="https://github.com/abworks-dev/onebot-fleet/releases/latest/download/OneBot-Fleet-Orca-v0.8.0-win-x64.zip"><strong>下载 Windows x64 插件</strong></a> ·
    <a href="documentation/install-orca.md">图文安装教程</a> ·
    <a href="https://github.com/abworks-dev/onebot-fleet/releases/tag/v0.8.0">发布说明与校验文件</a>
  </p>
  <p>OneBot 11　·　Orca 1.4.323+　·　Python 3.12–3.14　·　MIT</p>
</div>

OneBot Fleet 把多个 QQ 账号接到一个本机网关。你可以在 Orca 侧栏扫码登录、选择 Bot、设置谁能私聊或在群里提问，并查看每个账号的发送回执。也可以直接使用网关和 Python 适配器接入其他宿主。

<table>
<tr><th width="50%">账号与桥接</th><th width="50%">私聊与群聊授权</th></tr>
<tr><td valign="top"><img src="documentation/images/pool.png" alt="三个模拟 QQ 在线，已选择个人助手并开启运行保护" width="100%"></td><td valign="top"><img src="documentation/images/access.png" alt="私聊联系人、群成员和专用 Bot 的授权界面" width="100%"></td></tr>
</table>

截图使用离线模拟数据。示例号码和昵称只用于说明界面。

## 第一次使用 Orca

准备一台运行 Orca 桌面版的 Windows x64 电脑、一个本机 Bot，以及两个不同的 QQ 号。**管理员号**用于发送指令，**机器人号**用于收消息、扫码和回复。新安装默认只允许管理员私聊。

1. [下载插件 ZIP](https://github.com/abworks-dev/onebot-fleet/releases/download/v0.8.0/OneBot-Fleet-Orca-v0.8.0-win-x64.zip)，解压后在 Orca 中安装包含 `orca-plugin.json` 的 `onebot-fleet` 文件夹。
2. 打开右侧 **OneBot Fleet**，填写管理员 QQ 号，核对软件来源后准备运行环境。安装器使用独立 Python，无需手动搭建 Python 或 Node.js 环境。
3. 点 **添加账号**，填写机器人号，选择 **创建并启动**，再用对应手机 QQ 扫码。
4. 在 **连接到 Bot** 中选定目标，保存设置，启动桥接。用管理员号发一句「你好」，核对手机回复和面板回执。

> [!IMPORTANT]
> NapCat 是第三方软件。[原项目发布页](https://github.com/NapNeko/NapCatQQ/releases)已无可下载版本。本插件可检测匹配的本地程序或离线包。联网下载 NapCat 需要你明确同意使用 [v4.18.42 社区归档](https://github.com/XingYunStar/NapCatQQ/releases/tag/v4.18.42)。安装前会核对 SHA-256，校验值不能替代官方签名。安装前请阅读[来源、权限与离线选项](documentation/install-orca.md#安装前准备)。

## 日常使用

| 你想做什么 | 去哪里操作 |
| --- | --- |
| 加一个 QQ，或修改本地备注 | **账号与桥接** → 添加账号，或点账号右侧的 **···** |
| 自定义端口 | **端口设置** 改后续起点。已有账号先停桥接和该实例，再编辑端口 |
| 允许某位好友发消息 | **授权管理** → 授权联系人，按名称查找或输入 QQ 号 |
| 让群里指定成员使用 | **授权管理** → 授权群，选择专用低权限 Bot 和成员。仅处理符合规则的 @ 消息 |
| 切换会话模式 | 私聊可延续同一联系人的上下文，或每条新建。群聊可按成员隔离或群内共享 |
| 处理掉线 | **运行保护** 可随 Orca 启动、自动恢复并发送桌面提醒。需要扫码时由本人确认 |

## 选择接入方式

同一账号池只应有一个进程负责 OneBot 连接。使用 Orca 一体化面板后，不要再为同一批账号启动第二个网关或嵌入式适配器。

| 入口 | 使用场景 | 文档 |
| --- | --- | --- |
| Orca 桌面插件 | Windows x64，侧栏直接管理账号、Bot 与授权 | [安装与排障](documentation/install-orca.md) |
| 独立 Gateway | 多个本机应用共享连接、按规则接收各自的事件 | [网关协议](documentation/gateway.md) · [多应用示例](examples/gateway-v08.json) |
| Orca Bot CLI 适配器 | 已有独立网关，想单独运行 Orca 订阅端 | [手工部署](documentation/orca-bot.md) |
| Alma | 通过 Channels 插件与本机中继接入，已做离线集成测试 | [Alma](documentation/alma.md) |
| AstrBot | 使用原生平台适配器 | [安装与配置](documentation/astrbot.md) |
| Hermes | 在独立 profile 中使用兼容插件 | [源码部署](documentation/development.md#hermes) |

## 消息边界

- **私聊由收信账号回复。** 该账号不可用时不会换另一个账号私聊对方。群聊需同时通过群、成员和结构化 @ 校验。
- **优先避免重复。** 网关按事件和回复标识去重。发送结果不明时先核对，不自动补发。短时间内跨账号重复发送完全相同的文本可能被合并。
- **保护本地数据。** 登录状态、授权、会话关联和投递账本存放在本机。获准的消息会交给所选 Bot，其使用的模型或服务可能位于外部。不要把真实账号配置、二维码、令牌、运行日志或数据库提交到仓库。
- 当前主要支持 OneBot 11 结构化纯文本。图片、语音和文件不在通用网关的支持范围内。

## 开发与维护

[源码安装与测试](documentation/development.md) · [架构](documentation/architecture.md) · [账号准入](documentation/account-lifecycle.md) · [限流与恢复](documentation/resilience.md) · [构建 Orca 插件](tools/orca_installer/README.md)

本项目按 [MIT](LICENSE) 许可发布。外部软件及依赖适用各自的许可，详见 [第三方说明](THIRD_PARTY_NOTICES.md)。
