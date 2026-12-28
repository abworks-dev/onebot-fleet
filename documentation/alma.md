# OneBot Fleet v0.8 · Alma 通道插件与本机回环中继

Alma 适配由两部分组成，各自拥有独立进程边界与最小权限：

1. **本机窄权限回环中继**（`onebot-fleet-alma-bridge` / `src/onebot_fleet/alma_bridge.py`）：复用 `GatewayClient` 订阅 `onebot-fleet-gateway` 的独立应用路由，在 `127.0.0.1` 提供窄权限 HTTP/NDJSON 接口，并在本地 SQLite（WAL+FULL + `InstanceLock`）维护事件锚点与投递关联。
2. **Alma integration 插件**（[alma_plugin_onebot_fleet](../alma_plugin_onebot_fleet)）：遵循 Alma `>=0.4.3129` Channels API（`author: {name: "abworks-dev"}`、`type: integration`、`permissions: ["channels:register"]`、`activationEvents: ["onStartup"]`，标准 ESM `export async function activate` + 最小 `package.json` `"type": "module"`，零第三方依赖），仅通过原生 `fetch` + `Authorization: Bearer <bridge-token>` 访问回环中继，不持有 Gateway 或 OneBot 凭据。

**实机状态（unverified）：** 本实现目前仅完成了本机 Node.js（v24.22.3）宿主替身加载实际 `alma_plugin_onebot_fleet/main.js`、经真实回环协议连往 `AlmaBridge` + 真实 `GatewayCore` + 模拟 OneBot peer 的离线测试与 Orca+Alma 联合集成测试，**尚未在真实 Alma 客户端、真实 QQ / NapCat 或生产账号上联调**。

## 为什么不直接由浏览器 WebSocket 连 Gateway

`onebot-fleet-gateway` 强制每个请求（含 WS 握手）携带单一 `Authorization: Bearer <app-token>`，且严格校验 `Host` 并拒绝 `Origin` 与查询参数。浏览器/渲染进程原生 WebSocket 不能可靠注入自定义鉴权头。引入独立的本机回环中继后：

- Gateway 的鉴权、Origin 与查询参数拦截规则**零削弱**；
- Alma 插件使用原生 `fetch` 发送 `Authorization: Bearer <bridge-token>`，凭据绝不出现在 URL、正文、日志或示例文件中；
- Gateway 令牌、Bridge 令牌、OneBot 令牌完全分离，插件无法直接调用 Gateway 或 OneBot。

## 暂存插件与启动中继

1. 暂存插件源码到全新目录（绝不覆盖已有目录、不启用、不写凭据）：

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -B -m onebot_fleet.cli stage-alma --destination '<全新目录>/alma_plugin_onebot_fleet'
```

2. 准备 [examples/gateway-v08.json](../examples/gateway-v08.json) 与 [examples/alma-bridge.json](../examples/alma-bridge.json)，按 [examples/alma-bridge.env.example](../examples/alma-bridge.env.example) 在受控环境中注入两个**互不相同**的随机凭据（32–512 位可见 ASCII）。
3. 离线校验通过后再把 `enabled` 改为 `true` 并启动中继（安装发行包后可用 `onebot-fleet-alma-bridge`）：

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -B -m onebot_fleet.alma_bridge validate --config C:\pool\alma-bridge.json
.\.venv\Scripts\python.exe -B -m onebot_fleet.cli alma-bridge serve --config C:\pool\alma-bridge.json
```

4. 在 Alma 中加载暂存插件目录，在插件配置中确认 `bridgePort`、配置环境名 `tokenEnv`（默认 `ONEBOT_FLEET_ALMA_BRIDGE_TOKEN`，禁止在 `manifest.json` 写死密钥），再显式开启 `enabled: true`。

## 窄权限中继接口（无通用 RPC）

全部接口均强制单 `Authorization: Bearer <bridge-token>`、精确 `Host`（`127.0.0.1:<port>` 或 `localhost:<port>`）、无 `Origin`、无查询参数、无压缩：

| 路径 | 语义 |
| --- | --- |
| `GET /v1/alma/capabilities` | 返回通道版本、逻辑 `account`、纯文本与禁止附件/主动消息声明 |
| `GET /v1/alma/events` | 单连接 NDJSON 事件流；仅在插件连接时打开 Gateway WS，断线立即回收并把未回执事件转 `uncertain` |
| `POST /v1/alma/handoffs` | 插件回报 Alma `receive()` 结果：`queued`、`waiting`、`ignored`、`busy`、`duplicate`、`unknown` |
| `POST /v1/alma/replies` | 严格校验 `anchor`（`replyTo`）、`chatId`、`kind`、`account`、有效期与实时 Gateway 授权后发送纯文本回复 |

## 语义映射与防串台规则

- **入站保留：** 真实 `sender`（`{ id, name }`）、`kind`（`private`/`group`）、`mentioned`（群聊 `@` 布尔值）、稳定 `chatId`（`<kind>:<raw_chat_id>:<session_id[:16]>`）、`account` 及 128-bit 随机不可预测事件锚点 `obfa_<32hex>`。
- **交接状态映射：**
  - `queued` → Gateway `running`（仅表示 Alma 已接收入队，**不等于送达或任务完成**）；
  - `waiting` → Gateway `waiting_input`（等待宿主人工授权/选 Bot，有效期内允许后续锚定回复）；
  - `ignored` / `duplicate` → Gateway `cancel`（立即关闭回复权限）；
  - `busy` → Gateway `failed`（关闭回复权限）；
  - 异常或未知返回 → 保守记 `uncertain` 并关闭回复权限。
- **出站严格校验：** 插件与中继双层校验 `replyTo`、`chatId`、`kind`、`account`、有效期与授权全部匹配；严禁按最近消息猜测归属；无 `replyTo` 的主动消息、后续分段、重复占用锚点的不同正文、任何附件（`attachments`/`files`/`media`/`images`/`segments`）均明确抛错拒绝；仅在网关返回 `sent` 且带有效数字 `message_id` 时报告发送成功。
- **崩溃与丢失响应：** 桥接层在写入 SQLite `delivery='sending'` 后才用确定性 `reply_id(event_id)` 调用 Gateway `/replies`；响应丢失时复用 `GatewayClient` 查询原 `reply_id`；若仍无法确认或桥接进程重启，保守置为 `uncertain` 且禁止自动重发。

## 变更与回退说明

- v0.8.0 新增 `alma_plugin_onebot_fleet` 与 `onebot_fleet.alma_bridge*` 模块，未改动 v0.7 Gateway 协议或既有 Hermes/AstrBot 代码路径。
- 回退时只需在 Alma 中停用/移除插件、停止 `onebot-fleet-alma-bridge` 进程（保持 `enabled: false`），并保留 `alma-bridge.sqlite3` 供人工核查 `uncertain` 记录；无需改动或清空 Fleet 主库与 Gateway 队列库。
