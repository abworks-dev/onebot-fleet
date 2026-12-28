# OneBot Fleet — Alma Integration Plugin (`v0.8.0`)

本目录是面向 Alma（`>=0.4.3129`）的纯文本通道插件，通过本机窄权限回环中继 `onebot-fleet-alma-bridge` 接入 `onebot-fleet-gateway`。

**当前状态（实机未验证 / unverified）：** 本插件与回环中继仅完成了本机 Node.js 宿主替身 + 真实中继 + 真实 `GatewayCore` + 模拟 OneBot 的离线集成验证，**尚未在真实 Alma 客户端、真实 QQ / NapCat 或生产账号上联调**。

## 为什么采用本机回环中继

- `onebot-fleet-gateway` 强制每个请求与 WS 握手携带 `Authorization: Bearer <app-token>` 并拒绝 `Origin` 与查询参数；浏览器/渲染端原生 WebSocket 不能可靠注入自定义鉴权头。
- 插件仅使用原生 `fetch` + `Authorization: Bearer <bridge-token>` 访问 `http://127.0.0.1:<bridgePort>/v1/alma/*`。
- 插件**不持有** Gateway 令牌或 OneBot 令牌，也没有通用 RPC 或管理接口。

## 暂存安装（默认关闭，不写凭据）

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -B -m onebot_fleet.cli stage-alma --destination '<全新目录>/alma_plugin_onebot_fleet'
```

目标目录必须不存在；暂存产出 `manifest.json`（含 `author`、`type: integration`、`engines.alma: >=0.4.3129`、`permissions: ["channels:register"]`、`activationEvents: ["onStartup"]`）、`package.json`（最小 `"type": "module"` 声明，无第三方依赖）、标准 ESM 入口 `main.js`（`export async function activate`）与 `README.md`；不会启用插件，也不会写入任何凭据或修改 Alma 配置。

## 启动顺序与配置

1. 按 [examples/gateway-v08.json](../examples/gateway-v08.json) 启动 `onebot-fleet-gateway`。
2. 按 [examples/alma-bridge.json](../examples/alma-bridge.json) 与 [examples/alma-bridge.env.example](../examples/alma-bridge.env.example) 注入两个**互不相同**的随机环境变量令牌（Gateway 令牌与 Bridge 令牌），先运行校验，再显式把 `enabled` 改为 `true` 并启动中继：

   ```powershell
   $env:PYTHONPATH = 'src'
   .\.venv\Scripts\python.exe -B -m onebot_fleet.alma_bridge validate --config C:\pool\alma-bridge.json
   .\.venv\Scripts\python.exe -B -m onebot_fleet.alma_bridge serve --config C:\pool\alma-bridge.json
   ```

3. 在 Alma 中安装暂存插件目录，在插件设置中确认 `bridgePort` 与中继一致、通过环境注入 `tokenEnv`（默认 `ONEBOT_FLEET_ALMA_BRIDGE_TOKEN`，绝不在 `manifest.json` 或配置文件中硬编码令牌），确认无误后再开启 `enabled: true`。

## 安全与投递边界

- **入站语义：** 保留真实 `sender`、`kind`（`private`/`group`）、`mentioned`、稳定 `chatId`、`account` 及不可预测的事件锚点 `id`。准确区分并向中继回传 `queued`、`waiting`、`ignored`、`busy`、`duplicate` 与未知异常；`queued` 仅代表交接，不等于回复完成或 QQ 送达。
- **出站严格锚定：** 仅在 `replyTo`、`chatId`、`kind`、`account`、有效期与交接授权全部匹配时发送，绝不按最新消息猜测归属。
- **显式拒绝：** 缺少 `replyTo` 的主动消息或后续分段、重复占用已用锚点的不同正文、任何附件/媒体/文件/CQ 码均会明确抛出异常。
- **保守回执：** 仅当网关返回 `sent` 且带有效数字 `messageId` 时返回成功；失败、超时、断线或中继重启均保守转 `uncertain` 并抛错，不自动重发。

详见 [documentation/alma.md](../documentation/alma.md)。
