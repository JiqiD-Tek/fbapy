# 用户共享额度表结构

目标结构为三张表：`u_user_quota`、`u_user_quota_change`、`u_user_quota_recharge`。
用户的多个设备共用一个额度账户，使用明细按用户、设备和时间查询汇总，不新增 `u_user_usage`。
每次使用对应一条 CHAT 或 STORY 记录，设备事件明细合并在同一条额度变更记录中。

## 用户额度账户：u_user_quota

模型为 `UserQuota`，一个用户一条记录，通过 `user_id` 唯一约束保证。

| 字段               | 类型     | 含义                   |
|------------------|--------|----------------------|
| id               | BIGINT | 主键                   |
| user_id          | BIGINT | 额度所属用户 ID，非空、唯一      |
| balance_quantity | BIGINT | 尚未消费的总额度，包含冻结额度，默认 0 |
| frozen_quantity  | BIGINT | 已预占但未结算的额度，默认 0      |

可用额度为 `balance_quantity - frozen_quantity`。
数据库约束保证 `0 <= frozen_quantity <= balance_quantity`。
额度使用整数单位；充值的人民币金额和兑换额度由后续充值订单记录。
本账户不按日或周自动清零；如后续需要周期赠送额度，需要另行定义其有效期和消耗规则。

## 额度变更记录：u_user_quota_change

模型为 `UserQuotaChange`，同时记录额度变更和使用明细。

| 字段             | 类型              | 含义                                                            |
|----------------|-----------------|---------------------------------------------------------------|
| id             | BIGINT          | 主键                                                            |
| user_id        | BIGINT          | 额度所属用户 ID，非空                                                  |
| change_type    | VARCHAR(16)     | RECHARGE 充值、GRANT 赠送、CHAT 对话消费、STORY 故事消费、REFUND 退款、ADJUST 调整 |
| business_key   | VARCHAR(256)    | 服务端业务幂等标识，非空                                                  |
| quantity_delta | BIGINT          | 本次变更量，增加为正、扣减为负，不允许为 0                                        |
| balance_after  | BIGINT          | 变更后的总额度，包含冻结额度，不允许小于 0                                        |
| did            | VARCHAR(64)，可空  | 实际使用设备 DID，非设备业务为空                                            |
| usage_metrics  | JSON，可空        | 原始用量指标，如 ASR 时长、识别字符数、TTS 字符数                         |
| remark         | VARCHAR(500)，可空 | 变更说明                                                          |

唯一约束为 `(change_type, business_key)`。业务标识应在同类型内全局唯一，例如充值订单号、对话事件标识、故事任务标识。
原有事件的 `event_type` 归入 `change_type`，`event_key` 对应 `business_key`，重试必须使用相同类型和标识。
消费类型直接区分 CHAT 和 STORY，不再使用通用 CONSUME 类型，也不单独保存 event_type。
索引为 `(user_id, created_time)` 和 `(did, created_time)`。
REFUND 的方向由 `quantity_delta` 表示：退还使用额度为正，退回充值并收回额度为负。

此模型不继承逻辑删除字段；后续服务应仅追加变更记录，通过新的调整记录纠错。
冻结和解冻尚未接入，当前变更记录描述实际增加或扣减额度，不能将冻结动作记作消费。

## 使用记录约定

消费：`change_type` 为 CHAT 或 STORY，`quantity_delta` 为负，填写用户、设备和 `usage_metrics`。
例如：`{"asr_seconds":30,"asr_characters":100,"tts_characters":100}`。
充值和赠送：`quantity_delta` 为正，设备和 `usage_metrics` 为空。
本次消费额度为 `-quantity_delta`，不再重复保存 `quantity`。
按用户或设备汇总消费时，应筛选 `change_type IN ('CHAT', 'STORY')`；退款记录单独统计。
时间查询和日期汇总使用 `created_time`，当前没有单独的 usage_date 字段。
原始计量数据由后续服务校验为非负数，非使用业务和未知原始计量数据使用 NULL，不能当作 0。
当前设计覆盖实际额度变更，不将尚未扣费的请求或零扣费的遥测事件混入额度变更表。

`user_id` 为必填字段。
新消费必须由服务端确定并保存 `user_id`，异步任务应使用开始时确定的计费归属。
设备转移或解绑不应更改历史记录的 `user_id`。
当前仅支持微信小程序支付，微信 `openid` 保存在 `u_user.openid`，设置唯一约束；充值下单时从用户表读取，不在充值流水中重复保存。

账户沿用项目基类的时间、逻辑删除字段；额度变更记录仅包含时间字段。
上述 ID 均为逻辑关联，当前模型不增加数据库外键。

## 当前实施范围

当前已接入设备额度查询、设备使用结算、用户额度查询、充值订单和额度流水接口。
设备使用结算会在同一事务内锁定用户账户、扣减余额并写入 UserQuotaChange，业务键用于幂等。

切换目标是让 CHAT 和 STORY 直接使用用户账户。新流程接管设备上报和故事任务后，下线旧的 GET/POST `/device/usage`、设备周期配额配置及 `u_device_usage`、`u_device_usage_event` 两张表。切换前已执行的任务应在旧流程结清，新的计费请求使用新发放的业务标识，避免设备重试历史事件时扣减用户余额。

## 建议的并发扣费流程

一个用户可以绑定多台设备，一个设备也可以绑定多个用户。`u_user_device.is_primary` 标识设备额度主用户，首次绑定自动设为主用户，后续绑定默认不是主用户。设备额度始终从主用户账户读取和扣减。

1. 对单次费用已知的业务，在同一事务内按业务键防重、按可用余额条件扣款、追加消费流水。两台设备同时请求时，对同一用户账户的更新由数据库串行处理。
2. 对完成后才知道实际用量的业务，建议为每笔任务持久化业务键、用户、设备、预占量、状态和到期时间。若复用已有的持久化任务表，可直接保存这些字段；否则使用独立预占表，沿用账户的 `frozen_quantity` 作为冻结总额。
3. 启动任务前，在短事务内创建唯一预占记录并执行带条件的账户更新。仅当 `balance_quantity - frozen_quantity >= 本次预占量` 时增加冻结总额，任一步失败整体回滚。提交成功后启动外部 AI 调用。
4. 结算时锁定预占记录，验证当前状态，在同一事务中按实际用量扣减余额、释放该任务的全部预占、追加消费流水，并将预占标记为已结算。失败或取消且确认无消费时只释放预占。重复回调读取已处理结果。
5. 为每次调用设置可执行的用量上限，使实际费用受已预占额度覆盖。流式对话可分段追加预占，追加失败时停止下一段。有超时任务时先核实执行结果：已完成的补结算，已终止的释放，仍在执行的继续跟踪。结算与释放使用同一个状态条件，避免重复处理。

## 充值流水：u_user_quota_recharge

模型为 `UserQuotaRecharge`，一条记录对应一次本地充值订单和一次微信 JSAPI 支付。

| 字段               | 含义                                            |
|------------------|-----------------------------------------------|
| `recharge_no`    | 本地充值流水号，唯一；同时作为微信 `out_trade_no` 和业务幂等标识      |
| `user_id`        | 充值用户                                          |
| `amount_fen`     | 支付金额，单位分                                      |
| `credit_quantity` | 下单时确定的应到账总额度，含赠送额度，正整数 |
| `status`         | `PENDING`、`PAID`、`CLOSED`、`REFUNDED`、`FAILED` |
| `prepay_id`      | 创建预支付订单后保存                                    |
| `transaction_id` | 微信支付成功通知中的微信订单号，唯一                            |
| `paid_time`      | 本地确认支付成功时间                                    |

核心流程：

1. 服务端创建 `PENDING` 充值流水，保存本单的 `amount_fen` 和 `credit_quantity`，生成 `recharge_no` 作为微信 `out_trade_no`。
2. 从 `u_user.openid` 读取 JSAPI 用户标识，调用微信 JSAPI 下单，保存 `prepay_id`。
3. 微信通知到达后验签解密，按 `recharge_no`（即 `out_trade_no`）加锁查询流水。
4. 如果流水已经 `PAID`，直接返回成功，保证通知重复时不重复加额度。
5. 首次确认成功并核对支付金额后，将订单改为 `PAID`，按订单的 `credit_quantity` 入账，写入 `business_key=recharge_no` 的 `RECHARGE` 变更。
6. 额度账户、充值流水和额度变更必须在同一个数据库事务中提交。

客户端支付成功不能作为入账依据，必须以微信回调或主动查询到的微信成功状态为准。
