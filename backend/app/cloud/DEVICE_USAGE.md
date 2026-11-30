# 设备每日共享 AI 用量

按设备 DID 和业务日期累计用量。CHAT、STORY 共用每日额度，并通过 `record_usage` 记录事件。
`u_device_usage.quantity` 是当天累计用量，`u_device_usage_event.quantity` 是本次事件用量。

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
剩余额度 = max(每日额度 - 当日累计用量, 0)
```

ASR 使用实际识别秒数，直接按秒计费。LLM 真实按 token 计费，当前只有字符数时使用 4 units/字符做保守估算。
`asr_seconds`、`asr_characters` 和 `tts_characters` 都不能为负数。故事任务完成时 `asr_seconds=0`，但仍上报故事要求文本的
`asr_characters`，用于计算 LLM 文本用量。

## 配置

```dotenv
# 例如每日 100 万用量单位，约对应 1 元成本；不配置表示不限制
DEVICE_DAILY_AI_QUOTA=1000000
```

## 调用方法

```python
quantity = UsageCalculator.calculate_quantity(
    asr_seconds=30,
    asr_characters=100,
    tts_characters=100,
)
```

## 接口

`GET /api/v1/terminal/device/usage` 查询当前设备当天用量和剩余额度。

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
