# TTS 3.0 Inline Tag 与叹词组合异常记录

记录日期：2026-12-02。状态：用户已报告可复现现象，具体根因待确认。

## 用户报告的最小对照

| 完整输入                  | `stream_v3`（WebSocket）         | `v3`（HTTP） |
|-----------------------|--------------------------------|------------|
| `[crying]哎哟，我的龙屁股……唉` | 异常，结合此前反馈为标签被读出或出现 “audio tag” | 正常         |
| `[crying]我的龙屁股……唉`    | 正常                             | 正常         |

两条业务接口分别为 `POST /resource/huoshan/tts/stream_v3` 和 `POST /resource/huoshan/tts/v3`，
之后均通过 `GET /resource/huoshan/tts?token=...&type=mp3` 播放。
两条上游链路分别是 `/streaming-input`（WebSocket）和 `/streaming`（HTTP）。

以上是用户报告的听感结果。尚未确认用户此次使用的 speaker ID 和语速、音量设置；
下文服务端实验使用 demo 的默认音色，不等同于已在用户音色上完成复现。

## 从当前实现能确认的事实

- WebSocket 一次发送完整 `text.content`，没有把 `[crying]` 拆到多个消息中。
- 正文未进行 URL 编码；只对 URL 路径中的 speaker ID 编码。
- 未启用 SSML；`[crying]` 属于官方双向流支持的标签。
- 当前 WebSocket 初始化显式指定 `language_code: "zh"`，HTTP 未指定，使用上游默认值 `auto`。
- 当前服务支持通过请求参数显式设置 `enable_markdown_filter`；默认值为 `false`，保持官方默认行为。
  官方 Inline Tag 最佳实践要求开启 Markdown 过滤，这个开关应作为对照变量单独验证，不能预先断定是根因。
- 音频经过 Base64 解码后原样进入缓存，服务端没有将标签替换为 “audio tag” 的逻辑。

## 待验证假设：标签后首字符影响双向流处理

用户提出的解释是：双向流处理在标签后遇到“我”“你”等正文开头时能正确应用标签，
而遇到“哎”“啊”等叹词、标点或空格时，可能触发标签与正文边界处理的异常。
这可以作为排查方向，但目前没有官方材料或服务端内部日志证明存在这种“词首字判定”的解析状态机。

尤其不能把“遇到叹词就继续寻找下一个 `]`”或“这是官方已知缺陷”作为已确认的机制。
即使用例全部符合预测，也只能支持“结果与标签后的文本有关”，不能唯一排除模型生成、
文本归一化、韵律处理或特定音色的内容适配问题。

## 验证矩阵

下面的预测来自上述假设，均待使用同一音色试听验证。

| 完整输入              | 假设预测的 WS 结果 | 验证目的              |
|-------------------|-------------|-------------------|
| `[crying]我的，哎哟……` | 正常          | 代词开头，叹词在后         |
| `[crying]今天哎哟……`  | 正常          | 普通正文开头            |
| `[crying]你好……`    | 正常          | 代词开头对照            |
| `[crying]啊……`     | 异常          | 单独叹词开头            |
| `[crying]！我的……`   | 异常          | 标签后为全角感叹号         |
| `[crying]　哎哟……`   | 异常          | 标签后为全角空格 `U+3000` |
| `[crying]我哎哟……`   | 正常          | 在叹词前增加一个正文字符      |

补充对照包括 `[crying]hello`、单独 `[crying]`、标签后半角空格，
以及 `他[crying]说，哎哟我的龙屁股……唉`。这些也应记录实际听感，不能直接标为正常。

验证时固定 speaker、模型、语速、音量、编码和标签位置，每次只改变一个变量。
分别记录是否读出标签、是否漏字、哭腔是否生效，重复合成以排除偶发生成差异。
`enable_markdown_filter`、`language_code`、`text_normalization` 应分别比较，避免同时修改。
增加“我”等字符会同时改变词义、上下文和韵律，因此该实验不能单独证明解析器内部实现。

## 本地上游实验

实验使用 `S_GKcK2x2X1`，模型 `doubao-seed-tts-3.0`，默认语速、音量，
MP3 / 24000 Hz / 64000 bps。为收集文本对齐信息，HTTP 和 WS 均开启 `enable_subtitle`。
每项仅合成一次；这里记录的是协议及音频数据，不代表已经试听确认。

| 实验                                | 时长（秒） | 音频字节数 | 本地音频                                                   |
|-----------------------------------|------:|------:|--------------------------------------------------------|
| WS：`[crying]哎哟，我的龙屁股……唉`          | 6.264 | 50157 | [带叹词](diagnostic_crying_ws_interjection.mp3)           |
| WS：`[crying]我的龙屁股……唉`             | 3.672 | 29421 | [无叹词](diagnostic_crying_ws_plain.mp3)                  |
| HTTP：`[crying]哎哟，我的龙屁股……唉`        | 4.248 | 34029 | [带叹词](diagnostic_crying_http_interjection.mp3)         |
| HTTP：`[crying]我的龙屁股……唉`           | 3.648 | 29229 | [无叹词](diagnostic_crying_http_plain.mp3)                |
| WS 带叹词，改为 `language_code: "auto"` | 6.048 | 48429 | [auto 对照](diagnostic_crying_ws_interjection_auto.mp3)  |
| WS 带叹词，开启 Markdown 过滤             | 5.856 | 46893 | [过滤对照](diagnostic_crying_ws_interjection_markdown.mp3) |
| WS 带叹词，去掉 `[crying]`              | 3.672 | 29421 | [无标签对照](diagnostic_crying_ws_interjection_no_tag.mp3)  |

七次请求均收到正常的 `final(CLOSED)`，返回的字幕中没有 `[crying]` 或 “audio tag”。
字幕不等于独立的语音识别结果，不能据此断定音频没有读出这些内容。
哭腔也可能改变停顿及发音长度，时长差异不能单独证明标签被读出。

请求参数、返回事件与 `X-Tt-Logid` 保存在 [实验记录](diagnostic_crying_results.json)，
可用于同条件复现和向上游反馈。本地 MP3 受仓库忽略规则影响，不随 Git 提交保存。

## 工程处理建议

当前不在业务代码中自动添加“垫字”、零宽字符，或移动叹词和标签；
这些变换可能改变原文、情绪作用范围，也没有得到验证。

如果业务已经拿到完整文本，且同音色通过 HTTP 的实际听感稳定，可以显式选用 `v3` 单向流接口。
HTTP 单向流是完整文本输入、音频流式输出，不是必须等待完整音频生成的离线接口。
WebSocket 保留独立入口，不自动降级到 HTTP。

必须使用 WebSocket 时，先完成同音色的上述矩阵，并携带最小输入、初始化参数、音频及 log ID 向上游反馈。
如业务允许改写台词，可试验调整开头或标签位置，但应保留原文并试听确认，不能把该处理当作通用修复。

## 参考资料

- [双向流式语音合成（WebSocket）](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-websocket?lang=zh)
- [单向流式语音合成（HTTP）](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-http-streaming?lang=zh)
- [音频情感标签 Inline Tag 最佳实践](https://docs.volcengine.com/docs/doubao-voice/audio-emotion-tag-inline-best-practices?lang=zh)
