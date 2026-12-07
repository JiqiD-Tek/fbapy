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
| balance_quantity | BIGINT | 当前可用额度，默认 0 |

数据库约束保证 `balance_quantity >= 0`。用户注册时创建账户，已有用户缺少账户时在首次访问额度或充值到账时补建。开户赠送量由 `QUOTA_INITIAL_QUANTITY` 配置，同一账户只发一次，并记入 GRANT 流水。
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
| quantity_delta | BIGINT          | 实际账户变更量，增加为正、扣减为负，CHAT 和 STORY 在零余额时允许为 0 |
| balance_after  | BIGINT          | 变更后的账户余额，不允许小于 0                                        |
| did            | VARCHAR(64)，可空  | 实际使用设备 DID，非设备业务为空                                            |
| usage_metrics  | JSON，可空        | 原始用量指标，如 ASR 时长、识别字符数、TTS 字符数                         |
| remark         | VARCHAR(500)，可空 | 变更说明                                                          |

唯一约束为 `(change_type, business_key)`。业务标识应在同类型内全局唯一，例如充值订单号、对话事件标识、故事任务标识。
原有事件的 `event_type` 归入 `change_type`，`event_key` 对应 `business_key`，重试必须使用相同类型和标识。
消费类型直接区分 CHAT 和 STORY，不再使用通用 CONSUME 类型，也不单独保存 event_type。
索引为 `(user_id, created_time)` 和 `(did, created_time)`。
REFUND 的方向由 `quantity_delta` 表示：退还使用额度为正，退回充值并收回额度为负。

此模型不继承逻辑删除字段；后续服务应仅追加变更记录，通过新的调整记录纠错。

## 使用记录约定

消费：`change_type` 为 CHAT 或 STORY，`quantity_delta` 为负或零，填写用户、设备和 `usage_metrics`。
例如：`{"asr_seconds":30,"asr_characters":100,"tts_characters":100}`。
充值和赠送：`quantity_delta` 为正，设备和 `usage_metrics` 为空。
实际扣款为 `-quantity_delta`。原始用量按 `UsageCalculator` 换算，超过余额时只扣完余额；完整原始用量保留在 `usage_metrics`，不会因余额不足而丢弃。
按用户或设备汇总消费时，应筛选 `change_type IN ('CHAT', 'STORY')`；退款记录单独统计。
时间查询和日期汇总使用 `created_time`，当前没有单独的 usage_date 字段。
原始计量数据由后续服务校验为非负数，非使用业务和未知原始计量数据使用 NULL，不能当作 0。
零余额时的已完成消费同样保存流水，实际扣款为零。相同事件在充值后重试会读取已有流水，避免再次扣款。

`user_id` 为必填字段。
新消费必须由服务端确定并保存 `user_id`，异步任务应使用开始时确定的计费归属。
设备转移或解绑不应更改历史记录的 `user_id`。
当前仅支持微信小程序支付，微信 `openid` 保存在 `u_user.openid`，设置唯一约束；充值下单时从用户表读取，不在充值流水中重复保存。

账户沿用项目基类的时间、逻辑删除字段；额度变更记录仅包含时间字段。
上述 ID 均为逻辑关联，当前模型不增加数据库外键。

## 设备申请与结算

一个设备可以绑定多个用户。首次绑定默认成为主用户，此后新增绑定默认为普通用户。主用户解绑后，有效绑定可通过绑定接口显式设置 `is_primary=true` 承担后续用量。

设备调用 `GET /terminal/quota/device`，通过设备鉴权后直接获取主用户 `user` 和当前可用额度 `balance_quantity`。查询无需业务参数。

使用完成后调用 `POST /terminal/quota/device/usage`，传入查询得到的 `user.id`（字段名为 `quota_user_id`）、`event_type`、设备生成的全局唯一 `event_key` 和三项用量 `asr_seconds`、`asr_characters`、`tts_characters`。CHAT 同时上报 `content.user_message` 和 `content.replies`。

服务端按设备回传的 `quota_user_id` 锁定账户并结算，设备应保留本次使用开始时查询到的用户 ID。期间切换主用户或解除原用户绑定，已产生的用量仍计入原用户。结算响应返回本次扣费的用户及余额，后续查询额度返回新的主用户。余额不足时扣至零并保留完整用量与聊天记录，故事结算采用同样规则。扣费、消费流水、聊天记录在同一事务内提交，重试时沿用相同用户 ID 和事件标识。

用户接口位于 `/terminal/quota` 下。`GET /me` 返回账户额度，`GET /changes` 返回变更流水，`GET /usage` 仅返回消费记录。

`POST /terminal/recharge` 按 `amount_fen` 创建订单，到账量由服务端配置 `QUOTA_UNITS_PER_FEN` 计算。`GET /terminal/recharge` 分页查询本人的订单。微信支付通知地址配置为 `/terminal/recharge/notify` 对应的完整公网 URL。

### 已部署额度账户表的升级

允许消费事件在零余额时记账，需要替换旧版流水表上的非零约束。已建表时执行对应数据库的 SQL。

MySQL 8

```sql
ALTER TABLE u_user_quota_change
    DROP CHECK ck_user_quota_change_delta_nonzero,
    ADD CONSTRAINT ck_user_quota_change_delta_valid
        CHECK (quantity_delta <> 0 OR change_type IN ('CHAT', 'STORY'));
```

PostgreSQL

```sql
ALTER TABLE u_user_quota_change
    DROP CONSTRAINT ck_user_quota_change_delta_nonzero,
    ADD CONSTRAINT ck_user_quota_change_delta_valid
        CHECK (quantity_delta <> 0 OR change_type IN ('CHAT', 'STORY'));
```

若旧版 `u_user_quota` 已建表，部署新代码后执行对应数据库的 SQL。

MySQL 8

```sql
ALTER TABLE u_user_quota
    DROP CHECK ck_user_quota_frozen_nonnegative,
    DROP CHECK ck_user_quota_frozen_balance,
    DROP COLUMN frozen_quantity;
```

PostgreSQL

```sql
ALTER TABLE u_user_quota DROP COLUMN frozen_quantity;
```

### 已部署设备绑定表的升级

如果旧库的 `u_user_device` 尚无 `is_primary` 列，在切换应用前暂停绑定写入并一次性执行以下 SQL。每台设备按最早插入的绑定记录回填。已经指定主用户的库跳过此步骤。

```sql
ALTER TABLE u_user_device ADD COLUMN is_primary BOOLEAN NOT NULL DEFAULT FALSE;
UPDATE u_user_device SET is_primary = TRUE
WHERE id IN (
    SELECT first_id FROM (
        SELECT MIN(id) AS first_id FROM u_user_device GROUP BY device_id
    ) AS first_bindings
);
CREATE INDEX idx_user_device_device_primary ON u_user_device (device_id, is_primary);
```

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
