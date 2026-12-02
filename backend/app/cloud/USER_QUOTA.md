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

本次仅定义 ORM 模型、索引和约束，没有执行数据库变更，也没有接入充值、预占或扣费。
账户更新和包含使用明细的变更记录写入需要在后续服务中保证事务一致性及幂等性。
现有调用方尚未切换到 UserQuotaChange，本次不启用新的记账结构。

旧的 `u_device_usage`、`u_device_usage_event` 仍由现有 DeviceUsageService、CRUD 和设备用量接口使用，暂留用于过渡。
现有 DeviceUsageEvent 模型已要求 user_id，而旧记账方法尚未补传，因此旧记账方法也需要在服务切换时一起调整。
后续切换到用户账户和额度变更记录后移除两个旧模型和对应旧表，不引入新的周期汇总表。
不能将历史使用量直接当成实际扣款迁入变更表；历史记录没有可靠的用户归属和扣后余额，应保留归档。

## 充值流水：u_user_quota_recharge

模型为 `UserQuotaRecharge`，一条记录对应一次本地充值订单和一次微信 JSAPI 支付。

| 字段               | 含义                                            |
|------------------|-----------------------------------------------|
| `recharge_no`    | 本地充值流水号，唯一；同时作为微信 `out_trade_no` 和业务幂等标识      |
| `user_id`        | 充值用户                                          |
| `amount_fen`     | 支付金额，单位分                                      |
| `status`         | `PENDING`、`PAID`、`CLOSED`、`REFUNDED`、`FAILED` |
| `prepay_id`      | 创建预支付订单后保存                                    |
| `transaction_id` | 微信支付成功通知中的微信订单号，唯一                            |
| `paid_time`      | 本地确认支付成功时间                                    |

核心流程：

1. 服务端创建 `PENDING` 充值流水，生成 `recharge_no`，并将它作为微信 `out_trade_no`。
2. 从 `u_user.openid` 读取 JSAPI 用户标识，调用微信 JSAPI 下单，保存 `prepay_id`。
3. 微信通知到达后验签解密，按 `recharge_no`（即 `out_trade_no`）加锁查询流水。
4. 如果流水已经 `PAID`，直接返回成功，保证通知重复时不重复加额度。
5. 首次确认成功时，将流水改为 `PAID`，写入一条 `RECHARGE` 额度变更；通过 `change_type=RECHARGE`、`business_key=recharge_no`
   关联。
6. 额度账户、充值流水和额度变更必须在同一个数据库事务中提交。

客户端支付成功不能作为入账依据，必须以微信回调或主动查询到的微信成功状态为准。
