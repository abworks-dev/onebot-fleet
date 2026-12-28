# OneBot Fleet 本机文本网关

网关是第三种连接所有者。一个物理池只运行 Hermes Embedded、AstrBot Embedded 或独立网关中的一个。网关只需 Python 3.12–3.14、已有 aiohttp 和 SQLite。应用通过本机协议接入，无须导入机器人宿主或改 Fleet 源码。

```text
OneBot 主 / 备 WS
        ↕
 FleetCore ── 原账本、准入 revision、健康、成员预检、共享预算、止损
        ↓                                ↑
  单路由 → SQLite 队列 → 应用 WS → 锚定回复 ┘
                     ↘ HTTP 任务与投递查询
  独立通知凭据 → 同端口 Publisher → FleetCore
```

## 启动前检查

1. 复制 [JSON 示例](../examples/gateway.json)，替换示意 ID、端口、逻辑池名和本机绝对状态路径。也可使用结构相同的 UTF-8 TOML。路径指向原 Fleet 主库。仅全新隔离测试池可选择新路径。账本、侧库、配置和应用环境应由本机访问控制保护。
2. 通过受控进程环境注入 [变量名清单](../examples/gateway.env.example) 中对应的值。网关不读取 dotenv。账号沿用 Fleet 的 token_env，至少 16 个可见 ASCII 字符。应用令牌用独立高熵随机值，32–512 个可见 ASCII 字符，与其他应用及账号均不同。不得放进 URL、命令参数、日志或示例。
3. 校验后，确认旧连接所有者已退出并备份整套状态，再选择一个启动入口。安装发行包后的独立命令是 `onebot-fleet-gateway`，源码和两个兼容命令也可使用。

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -B -m onebot_fleet.gateway validate --config C:\pool\gateway.json
.\.venv\Scripts\python.exe -B -m onebot_fleet.cli gateway serve --config C:\pool\gateway.json
.\.venv\Scripts\python.exe -B -m hermes_onebot_fleet.cli gateway status --state C:\pool\state.sqlite3
```

`validate` 只检查结构、权限和环境引用，不开库、不联网，不证明端口可用、账号在线或数据库完整。`serve` 获取原实例锁、打开持久状态并绑定 127.0.0.1。端口占用、锁冲突、凭据或数据库异常会非零退出。监听成功只说明本机服务已启动，账号可处于重连中。Ctrl+C 关闭客户端、连接、队列和锁。`status` 只读队列聚合，缺库报错。旧 accounts、health、budget、reads、stoploss 和 status 命令继续使用原主库路径。切勿向应用开放这些命令。

## 策略与事件

- 顶层字段为 host（固定 127.0.0.1）、port（1024–65535）、fleet、apps、routes。账号 WS 也只接受 127.0.0.1 显式端口。fleet 沿用原 Settings 的准入、预算、只读配额、重连和止损。禁止嵌套 fleet.publisher 和宿主会话选项。未授权用户、机器人自身、非结构化消息、媒体、缺少真实群 @、白名单外群都由内核拒绝。
- 每条路由显式声明 app、project、role、priority（非负整数）、chat_type、users。私聊按真实用户，群聊要求 group 和成员同时匹配。可指定结构化 mention 的机器人 ID，以及按规范化文本开头匹配的大小写敏感 prefix。前缀保留给应用。数值最小的优先级获选，同级多条命中或无命中均拒绝，不按文件顺序兜底。跨号仍按逻辑池、聊天、用户、秒和正文去重，同秒相同内容可能合并。
- 会话标识由应用、项目、角色、逻辑池、聊天类型及 ID 派生。群 session 默认为 per_user，另含真实用户，shared 供群成员共享。标识只供关联，不能授权发送。应用、角色和项目名称由运维定义，勿在名称中写私密信息。
- 普通应用须 subscribe，按需授予 reply 和 report。visible_fields 默认空，仅控制 message 内 text、user_id、chat_type、chat_id、timestamp、mentioned_bots、logical_id、physical_account。其余信封字段固定。配置 concurrency 默认 1、上限 32，queue_limit 默认 64、上限 4096，reply_limit 默认 1、上限 16。reply_ttl 默认 900 秒，取原入站落库时间加该值与 Fleet 待处理年龄上限的较小值。时间为 Unix 秒。重连、重新放行或修改配置不会延长已存期限。
- 每应用一个 WS，独立发送循环。排队容量只计 queued，满时记录 denied / queue_full。已派发和执行中任务占并发位，相同会话一次只派发一件。慢应用不会在 Fleet 入站线程等待模型完成。队列不是无限存储，需监控磁盘和积压。

## v1 客户端契约

每个请求包括 WS 握手均使用单个 `Authorization: Bearer <app-token>`。Host 使用 `127.0.0.1:<port>` 或 `localhost:<port>`。禁止 Origin、查询参数及压缩请求。HTTP 写入用 application/json，拒绝额外字段、重复键和非文本消息。错误包含 error，401 鉴权失败、403 权限不足、404 本应用不可见、409 状态或幂等冲突、503 服务不可用。无通用 OneBot 动作、凭据读取或管理接口。

| 操作 | 权限与语义 |
| --- | --- |
| GET /v1/gateway/capabilities | 本应用版本、权限、字段、上限及通知别名 |
| WS /v1/gateway/events | subscribe，接收 message，发送 ACK |
| POST /v1/gateway/tasks/{id}/ack | subscribe，正文 {}，等价于 WS ACK |
| GET /v1/gateway/tasks/{id} | subscribe，返回 status、reason、expires_at、result |
| POST /v1/gateway/tasks/{id}/status | report，正文如 {"status":"running"}，完成或失败时可带 result 纯文本 |
| POST /v1/gateway/tasks/{id}/cancel | subscribe，正文 {}，关闭未结束任务的后续权限。正在发送时拒绝，外部进程自行停止 |
| POST /v1/gateway/replies | reply，正文只含 event_id、reply_id、text |
| GET /v1/gateway/deliveries/{reply_id} | reply，返回 task_id、reply_id、status、message_id |

下列事件、确认、回复和完成上报按时间顺序列出。实际 ID 由网关生成，v1 一事件一任务，两者同值。应用先持久化关联再确认，先提交回复再上报终态。

```jsonl
{"version":1,"type":"message","event_id":"e1","task_id":"e1","session_id":"s1","expires_at":1900000000,"project":"demo","role":"assistant","message":{"text":"hello","user_id":"20001","chat_type":"private"}}
{"type":"ack","task_id":"e1"}
{"event_id":"e1","reply_id":"job-17-part1","text":"已处理"}
{"status":"completed","result":"已生成摘要"}
```

ACK 获得 accepted 后可上报 running 或 waiting_input，再转回 running 或结束为 completed、failed。取消产生 cancelled。等待输入仍占用会话和有效期，应用可通过自己的界面继续，不会自动合并下一条 QQ 消息。仅有 reply 而无 report 时首条成功回复结束任务。纯订阅者可用 cancel 释放占位。应用报告的结果保存在本机队列中，未自动发往 QQ。只提交允许持久化的文本。

回复 ID 在应用内稳定，1–160 个 ASCII 字母、数字、下划线、点、冒号或短横线。正文 1–4000 字，禁止全空白、段数组或指定收件人。相同 ID 和相同事件内容返回原投递记录，变更事件或内容为 409。即便更换 ID，同事件相同内容、超过限额、投递中或失败后也拒绝。响应丢失先查原 ID。pending / sending 是本地投递状态，sent 须有 OneBot message_id，failed 表示已知失败，uncertain 表示无法确认。只有成功的 OneBot ACK 能证明对端接口已确认，不能据此推断任务成功或人已读。

私聊只使用实际接收号，离线安全失败。群聊由 FleetCore 选择健康主备号并做成员预检。每次发送沿用原消息、目标、准入 revision、路由、有效期和任务状态复核，预算与止损对所有发送生效。发送后不因超时切换账号重发。

## 主动通知与旧 Publisher

独立网关的通知回执保留 account 键，值固定为 null，避免向只知道别名的客户端泄露物理号。嵌入式 Publisher 保留原响应。

独立 notify 应用只允许配置 notify_targets 别名到白名单内规范目标，可保留 max_per_hour、quiet_hours。不要将其凭据交给普通应用。沿用同一个端口、Publisher 账本与稳定的 client ID、publication_id。POST /v1/publications 接受 `{"publication_id":"daily-17","target":"standup","text":"例会提醒"}`，202 后用 GET /v1/publications/{id} 或 GET /v1/status 查询。保留原限速、静默时段、待发过期、unknown 不重试策略。不得把普通回复包装为通知。迁移时沿用原客户端 ID 和别名，重启前核查已有 pending 记录，重新启用对应权限可能触发原有待发通知。

## 状态、迁移和回滚

1. 停旧所有者，备份主库以及 accounts、health、budget、reads、stoploss、publications 和其他已有侧库与 WAL 文件。保留逻辑池、完整账号和同一路径，核对原准入、预算策略、人工 hold 与未明记录。锁只保护同一路径，另建目录无法防止双开，还会丢失保护历史。
2. 网关增加 `<state_path>.gateway.sqlite3`，独立 WAL、FULL、user_version 1。队列存消息锚点、策略及目标绑定、任务结果和投递摘要。原库仍存正文。当前无自动清理任务结果和幂等记录的机制。更高或不兼容的队列版本拒绝打开，不做降级重建。
3. 原 handed_off 代表本地交接。队列只自动派发仍为 queued 且原交接可确认的事件。未派发过期为 expired。dispatching、dispatched 未 ACK 即掉线转 uncertain，已 ACK 可继续 HTTP 上报。重启时所有未结束的已派发、执行、等待输入和未确认的投递转 uncertain。已派发跨过期限同样转 uncertain。跨库提交缝隙、进程中断或对端丢包可能造成丢失，无法保证 exactly-once。人工核对前禁止换 ID、换号、清库或自动重做。
4. 回滚先停网关和应用，检查未明执行、原 Publisher pending 与预算，再以同一套兼容状态启动一个旧所有者。保留网关侧库以便回查。避免恢复旧快照覆盖新发送记录。若旧版无法识别已迁移的保护库，保持停机并离线核对，禁止清空。

## 客户端与验证

- [Orca 一体化插件](install-orca.md)提供账号、登录、绑定和授权界面。已使用插件管理账号池时，不要再为这些账号启动另一个独立网关。
- [Orca Bot 客户端](orca-bot.md)与 [Alma 中继](alma.md)可使用[多应用配置](../examples/gateway-v08.json)订阅不同的路由。Alma 仅经过离线宿主验证。
- [源码部署与测试](development.md)说明开发依赖和测试命令。
