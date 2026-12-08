# MongoDB 文档约定

- 字段统一使用 snake_case。设备标识使用 `did`，关联 SQL 记录使用 `baby_id`、`user_id`，多个玩偶使用 `toy_ids: list[int]`。
- 时间字段统一使用 `created_time`，保存带时区的 Python datetime，截断到秒，交由驱动写成 BSON Date；MongoDB 内部保存 UTC，读取及接口展示使用项目时区。
- 接口时间统一展示为 `YYYY-MM-DD HH:mm:ss`。时间范围查询使用 `[start_time, end_time)`，按 `created_time` 倒序；聊天分页额外按 `_id` 倒序，保证同一秒内分页排序稳定。
- `created_time` 表示记录首次产生的时间：事件取服务器接收 MQTT 消息的时间；聊天取首次结算流水的时间。聊天重试不改变时间和内容。
- 集合按型号区分，例如 `js61_events`、`js61_chats`，文档不再重复保存 `model`。

| 集合 | 字段 | 用途 |
| --- | --- | --- |
| events | `_id` | MongoDB 自动生成的 ObjectId |
| events | `created_time`、`baby_id`、`did` | 时间、宝宝归属和设备来源 |
| events | `toy_ids` | 本次事件关联的玩偶；未上报时为 `[]` |
| events | `topic` | 完整 MQTT 路由，例如 `js61/DEVICE_001/up/event` |
| events | `service` | 业务名称，例如 `play`、`active`；未上报时为空字符串 |
| events | `payload` | JSON 业务载荷文本，存在外层 `payload` 包装时只保存其内容 |
| chats | `_id` | `chat:{event_key}`，用于一轮聊天的幂等补写 |
| chats | `created_time`、`baby_id`、`did`、`user_id` | 时间、宝宝归属、设备来源和聊天归属用户 |
| chats | `content` | 一轮用户消息和所有玩偶回复的结构化对象 |

旧事件的 `ts` 需要迁移为 `created_time`，否则新的时间范围查询无法读取这些记录。
部署前运行 `python -m backend.scripts.migrate_mongo_documents`（MongoDB 5.0+）；脚本可重复运行，保留 `_id`、业务载荷及聊天幂等标识，不删除文档。
