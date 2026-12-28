# 在 Orca 安装 OneBot Fleet

[返回项目首页](../README.md) · [下载插件](https://github.com/abworks-dev/onebot-fleet/releases/download/v0.8.0/OneBot-Fleet-Orca-v0.8.0-win-x64.zip) · [下载 SHA-256 校验文件](https://github.com/abworks-dev/onebot-fleet/releases/download/v0.8.0/OneBot-Fleet-Orca-v0.8.0-win-x64.sha256)

## 安装前准备

- **电脑**。Windows x64，Orca 桌面版 1.4.323 或更高，至少 900 MB 可用空间。需要 Windows 自带的 `curl.exe` 和 `tar.exe`。首次联网安装约下载 136 MB。无需预装 Python、Node.js 或 Git。
- **Bot**。先在 Orca 创建一个能正常对话的本地 Bot。先测试私聊。若还要开放群聊，请另建一个只有必要权限的 Bot。
- **两个不同的 QQ 号**。管理员号是你在手机上发消息的号。机器人号是接收并回复消息的号。请确认自己有权使用这两个号。不要让别的 OneBot 客户端同时接管同一个机器人号。
- **访问范围**。Orca 要求批准受信任的本地工作进程和桌面通知。工作进程以当前 Windows 用户权限运行，能下载和启动程序。请先核对仓库与版本。

> [!WARNING]
> NapCat 是第三方软件，使用前请评估账号和服务可用性风险。[原项目发布页](https://github.com/NapNeko/NapCatQQ/releases)当前没有可下载的版本。若没有匹配的本机程序或离线包，面板会询问是否使用 [XingYunStar 保存的 v4.18.42 Windows Node 包](https://github.com/XingYunStar/NapCatQQ/releases/tag/v4.18.42)。不同意就不会下载。固定哈希可以检验文件是否匹配，无法替代官方签名。

## 1. 安装插件

在 [Release](https://github.com/abworks-dev/onebot-fleet/releases/tag/v0.8.0) 的 Assets 区域下载 **OneBot-Fleet-Orca-v0.8.0-win-x64.zip**。GitHub 自动生成的 Source code 是整个项目的源码。

用 PowerShell 可以检查下载文件。将 ZIP 和同名的 `.sha256` 放在同一目录，再从该目录运行以下命令。

```powershell
$name = 'OneBot-Fleet-Orca-v0.8.0-win-x64'
$actual = (Get-FileHash -LiteralPath "$name.zip" -Algorithm SHA256).Hash
$expected = (Get-Content -LiteralPath "$name.sha256" -Raw).Split(' ')[0]
if ($actual -ne $expected) { throw '校验失败，请停止安装' }
```

将 ZIP 解压到一个可长期保留的文件夹。打开 Orca 插件管理，选择从本地文件夹安装，定位到 **包含 `orca-plugin.json` 的 onebot-fleet 子目录**，按提示核对并批准。

<details>
<summary>没有找到本地文件夹安装入口？用 Orca CLI 安装</summary>

在解压后能看到 `onebot-fleet` 子目录的位置打开 PowerShell。默认安装路径下可执行以下命令。

```powershell
$orca = Join-Path $env:LOCALAPPDATA 'Programs\orca\resources\bin\orca.exe'
$folder = (Resolve-Path .\onebot-fleet).Path
& $orca plugin inspect $folder
& $orca plugin install $folder
```

如果显示 `approval_required`，核对来源、版本和权限后，使用 Orca 为这份文件生成的带 `--approve` 指纹的命令。不要照抄别人的指纹。非默认安装需把第一行改成自己的 Orca CLI 路径。

</details>

## 2. 准备本机环境

打开 Orca 右侧的 **OneBot Fleet**。填写管理员号，确认程序来源，再点 **下载并安装** 或 **准备本机环境**。安装期间保持 Orca 运行。出现「添加第一个 QQ 账号」即表示本机控制器已准备好。

<p><img src="images/welcome.png" alt="首次设置，显示 NapCat 来源、管理员号输入框和下载确认项" width="355"></p>

<details>
<summary>离线安装与检测位置</summary>

组件列表见 [downloads.json](../orca_plugin_onebot_fleet/downloads.json)。按文件名把匹配的嵌入式 Python ZIP、十个 wheel 和 NapCat ZIP 放到 `%LOCALAPPDATA%\OneBotFleet\packages`，然后点击「重新检测」。下载目录里的同名 NapCat 压缩包也能被识别。离线准备安装文件后，实际登录 QQ 和请求在线模型仍可能需要网络。

安装器也会检查当前用户的 `Downloads\NapCat.Shell.Windows.Node`、`NapCat` 和 `%LOCALAPPDATA%\NapCat` 中的关键程序文件。已有账号池会优先使用已登记的控制器，不会在相同位置重新初始化。

</details>

## 3. 添加机器人账号并扫码

点击 **添加账号**，输入机器人 QQ 号。第一个号默认使用 OneBot 3001 和管理端口 6099。新增时两个端口一起递增，其中一个被占用就跳过这一对。可以分别自定义两个端口，范围为 1024 至 65535，同一端口只能分配一次。

<p><img src="images/add-account.png" alt="添加机器人号并查看推荐的 OneBot 和管理端口" width="355"></p>

点击 **创建并启动**。等到二维码出现，用机器人号对应的手机 QQ 扫码并确认。如果收起了二维码，点击该账号下方的 **扫码登录**。过期后可点 **刷新二维码**。刷新只影响对应的待登录实例。

**不要把登录二维码、令牌或带真实号码的截图发给别人。** 正常扫码不需要打开 NapCat 管理网页或填写访问令牌。

## 4. 连接 Bot 并验收

1. 等待账号显示「就绪」。在「连接到 Bot」里选择目标，列表为空时先点「刷新 Bot 列表」。
2. 私聊默认选「独立会话」，同一联系人可以追问。选择「每条新会话」后，每条消息都会新建对话。Bot 自身的长期记忆策略由宿主决定。
3. 点 **保存设置 → 启动桥接**。检查账号显示「在线」，面板底部的已核验数量与已登录账号数量一致。
4. 用管理员 QQ 给机器人号发一条普通文字。确认手机只收到一次回复，再核对面板计数。测试多个号时，使用不同的测试文本并等上一条回复完成后再发。

<p><img src="images/pool.png" alt="三账号已核验，可以查看会话、回执与运行保护" width="355"></p>

## 5. 授权其他人或群

未授权的请求不会送给 Bot。**私聊和群聊要分别授权**。请先确认 Bot 能访问哪些工具和数据。

- 私聊选择「授权联系人」，按好友名查找或输入 QQ 号。待审核列表也可直接选人。
- 群聊选择「授权群」，选定群、专用低权限 Bot 和允许的成员。确认 Bot 的权限范围，再保存。群内必须由获准的成员真正 @ 接入账号才能触发。
- 需要独立上下文时选「按成员隔离」。选「群内共享」前，先确认成员可以看到共同上下文。
- 撤销后新请求会按更新后的规则处理。撤销不会清空历史会话。

<p><img src="images/access.png" alt="授权联系人和已配置群" width="45%"> <img src="images/group.png" alt="选择群专用 Bot、会话范围和允许的成员" width="45%"></p>

## 6. 运行保护与排障

在 **运行保护** 勾选所需功能并保存。随 Orca 自动启动会在当前 Windows 用户的启动目录登记快捷方式。监控程序等 Orca 和正式插件可用后再恢复服务。手动停机优先于自动恢复。桌面提醒仅显示端口和状态。

| 现象 | 处理 |
| --- | --- |
| 安装下载失败 | 检查网络、可用空间与安装包来源，点「重新检测」。已校验的缓存可以复用 |
| 点击启动后没有二维码 | 约 18 秒后查看提示，点「重新取码」。若提示重复登录，先核对所选账号和其他电脑上的登录状态 |
| 管理端口可用，但账号未就绪 | 先确认扫码账号正确。管理端口开放不能证明 OneBot 已通过身份核验 |
| 添加账号按钮不可用 | 等当前回复完成，停止桥接后添加，再启动桥接。修改已有端口还要先停止该账号 |
| 私聊无回复 | 核对管理员号、好友关系、Bot 绑定、在线状态和授权名单。结果不明时先核对手机，不要连续补发 |
| 反复掉线 | 网络恢复后会重新核验身份。客户端退出后按 8、30、120 秒间隔有限重试。扫码失效、端口冲突或保护状态需要人工处理 |

## 更新、停用和隐私

先关闭自动启动并保存，等未完成任务结束，再停止桥接和对应账号。更新时保留原数据目录和完整账本，避免两个版本同时接管同一账号。卸载界面插件不等于清除本机服务和数据。

本机数据默认位于 `%LOCALAPPDATA%\OneBotFleet`。请勿公开账号池配置、聊天数据库、授权、登录目录或状态文件。仓库截图由离线模拟数据生成，所有示例号码、昵称和回执均为演示用途。
