# 设备每日共享 AI 用量

按设备 DID、统计类型和周期起始日期累计用量。CHAT、STORY 共用当前周期的额度，并通过 `record_usage` 记录事件。
`u_device_usage.quantity` 是当前周期累计用量，`u_device_usage_event.quantity` 是本次事件用量。

`u_device_usage.usage_type` 区分 `DAY`（按日）和 `WEEK`（按自然周）。
`usage_date` 是周期起始日：日统计为当天，周统计为周一，周一至周日共用同一份额度。
日期按服务端配置的时区确定；事件明细的 `usage_date` 仍保存实际发生日期。

## 价格说明

以下为当前用量算法采用的估算价格：

| 服务        | 通俗说明        | 估算价格                            |
|-----------|-------------|---------------------------------|
| ASR（语音识别） | 把用户的语音转成文字  | 每分钟 0.075 元（每小时 4.5 元）          |
| LLM（大模型）  | 理解输入文字并生成回复 | 每 1,000 字符 0.004 元，输入和输出字符数合计计算 |
| TTS（语音合成） | 把回复文字转成语音   | 每 1,000 字符 0.3 元                |

ASR 按实际秒数计算，每秒 0.00125 元。TTS 对应豆包 TTS 2.0 / 声音复刻 2.0 的字符单价。

LLM 实际按 token 计费；代码注释中的输出价格约为每 1,000 token 0.0036 元，不能直接视为每 1,000 字符的价格。当前算法用每
1,000 字符 0.004 元做保守估算。

例如：识别 1 分钟语音，得到 1,000 个输入字符，再生成并合成 1,000 个回复字符，估算总成本为：

```text
语音识别：0.075 元
大模型：  2,000 ÷ 1,000 × 0.004 = 0.008 元
语音合成：1,000 ÷ 1,000 × 0.3   = 0.3 元
合计：    0.383 元（383,000 个用量单位）
```

## 计算公式

用量单位按成本估算：1 元对应 1,000,000 个用量单位。

```text
ASR 用量 = asr_seconds × 1,250
LLM 用量 = (asr_characters + tts_characters) × 4
TTS 用量 = tts_characters × 300
本次用量 = ASR 用量 + LLM 用量 + TTS 用量
剩余额度 = max(周期额度 - 当前周期累计用量, 0)
```

ASR 使用实际识别秒数，直接按秒计费。LLM 真实按 token 计费，当前只有字符数时使用 4 units/字符做保守估算。
`asr_seconds`、`asr_characters` 和 `tts_characters` 都不能为负数。故事任务完成时 `asr_seconds=0`，但仍上报故事要求文本的
`asr_characters`，用于计算 LLM 文本用量。

## 配置

```dotenv
# 按日：每天 100 万用量单位，约对应 1 元估算成本
DEVICE_USAGE_TYPE=DAY
DEVICE_AI_QUOTA=1000000
```

配置周限额时使用：

```dotenv
# 按周：每周 700 万用量单位，约对应 7 元估算成本
DEVICE_USAGE_TYPE=WEEK
DEVICE_AI_QUOTA=7000000
```

默认按日统计；不配置 `DEVICE_AI_QUOTA` 表示不限制，配置为 `0` 表示没有可用额度。
原配置名 `DEVICE_DAILY_AI_QUOTA` 已更名为 `DEVICE_AI_QUOTA`，数值表示所选周期的总额度。
更改统计类型后按新类型记录后续用量，历史记录保留，不自动回算；应在新统计周期开始时切换类型。

## 调用方法

```python
quantity = UsageCalculator.calculate_quantity(
    asr_seconds=30,
    asr_characters=100,
    tts_characters=100,
)
```

## 接口

`GET /api/v1/terminal/device/usage` 查询当前设备当前周期的用量和剩余额度。
响应 `data` 示例：

```json
{
  "did": "设备 DID",
  "usage_type": "WEEK",
  "usage_date": "2026-11-30",
  "quota": 7000000,
  "quantity": 383000,
  "remaining_quantity": 6617000
}
```

额度字段为 `quota`，替代原来的 `daily_quota`。周额度查询中的日期始终为本周周一。

`POST /api/v1/terminal/device/usage` 上报一次用量：

```json
{
  "event_type": "CHAT",
  "event_key": "本次事件唯一标识",
  "asr_seconds": 30,
  "asr_characters": 100,
  "tts_characters": 100
}
```

同一个 `event_key` 重试时不会重复累计。STORY 使用相同字段，将 `event_type` 设为 `STORY`、`asr_seconds` 设为 0，并保留故事要求文本的
`asr_characters`。

## 数据库结构更新

唯一约束由 `(did, usage_date)` 改为 `(did, usage_type, usage_date)`。
已有数据库需先运行对应的结构更新脚本，历史汇总记录标记为 `DAY`，用量和事件明细保留：

- MySQL：`migrations/20261130_device_usage_period.mysql.sql`
- PostgreSQL：`migrations/20261130_device_usage_period.postgresql.sql`

新数据库按当前模型建表即可。这些脚本未自动执行。
