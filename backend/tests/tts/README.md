# TTS 3.0 标签 demo

`[crying]` 与“哎哟”组合的异常、待验证假设和对照实验见 [Inline Tag 排查记录](INLINE_TAG_NOTES.md)。

保留两个独立文件，直接使用项目中的 service：

| 文件 | 使用的服务 | 上游协议 | 默认输出 |
| --- | --- | --- | --- |
| [tts_v3.py](tts_v3.py) | `TTSV3Service` | HTTP 单向流 | 同目录下 `tts_v3.mp3` |
| [tts_stream_v3.py](tts_stream_v3.py) | `TTSStreamV3Service` | WebSocket 双向流 | 同目录下 `tts_stream_v3.mp3` |

音色、文本、语速、音量和输出路径集中在各文件的 `main()` 开头，直接修改即可。
凭证由 service 读取项目配置，脚本不包含 API Key，也不自行实现网络协议或重试。
默认文本含 `[sad]` 和 `[happy]`，保存在 UTF-8 源文件中。

在项目根目录运行：

```powershell
.venv\Scripts\python -m backend.tests.tts.tts_v3
.venv\Scripts\python -m backend.tests.tts.tts_stream_v3
```

例如将 `speech_rate = 20`、`loudness_rate = -20` 可验证语速、音量调整。
V3 将百分比按 `1 + value / 100` 转为 `voice_settings.speed` 和 `volume`，
并限制在 `0.5～2.0`：默认 `0 → 1.0`，`20 → 1.2`，`-20 → 0.8`。

两个脚本均调用 `service.submit(HuoshanStreamTTSParam(...))` 提交任务，
再使用 `tts_cache.get_audio_bytes()` 等待合成完成、读取音频，最后保存 MP3。
空音频会抛出异常，上游错误详情由 service 记录日志。
完整收到音频只能证明协议及合成请求成功，标签表达效果还需要试听确认。

## 多方言 demo

两个独立脚本继续直接使用 service，不需要命令行参数：

```powershell
.venv\Scripts\python -m backend.tests.tts.tts_v3_dialect
.venv\Scripts\python -m backend.tests.tts.tts_stream_v3_dialect
```

分别使用 `TTSV3Service` 和 `TTSStreamV3Service`，通过 `language_code` 指定方言。
音色、台词、语速、音量、输出目录和方言列表均在各自 `main()` 开头修改。
默认遍历普通话、粤语、北京话、长沙话、东北话、河南话、湖北话、客家话、闽南语、
南昌话、南京话、陕西话、山东话、上海话、四川话、台湾口音、唐山话和天津话，共 18 项。

每项分别生成 `tts_v3_<language_code>.mp3` 或 `tts_stream_v3_<language_code>.mp3`，
保存到脚本所在目录；只需部分方言时，删减 `dialects` 列表即可。
单个方言失败后继续其余项目，结束时汇总失败项。

这里使用官方语种代码，例如四川话 `zh-CN-x-sichuan`、粤语 `yue`，不会把方言名称添加到正文中。
两条 V3 服务和业务 API 均已支持该字段；未传时保留原来的行为：HTTP 使用上游默认值，WebSocket 使用 `zh`。
方言效果需要试听评估，普通文本不会因此自动翻译成对应方言的词汇。
支持范围以官方[语种列表](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-language-support?lang=zh)为准。

## V3 第一阶段表达参数

HTTP 和 WebSocket 两条 V3 service 都支持以下参数：

| 参数 | 位置 | 说明 |
| --- | --- | --- |
| `pitch` | `voice_settings` | 音高偏移，`-12～12` |
| `instructions` | `voice_settings` | 表达指令，例如 `温柔自然`、`自然的四川话` |
| `dialect_boost` | `voice_settings` | 依据第一条 `instructions` 增强方言；开启时必须提供 instruction |
| `pronunciation_dictionary` | 请求体或 WebSocket `init` | `tone` 规则，例如 `北京/(bei3)(jing1)`、`AI/人工智能` |
| `enable_markdown_filter` | 请求体或 WebSocket `init` | Markdown、LaTeX、Inline Tag 解析开关 |
| `text_normalization` | 请求体或 WebSocket `init` | 数字、日期等文本归一化开关 |

默认值保持官方默认行为：`pitch=0`、空 `instructions`、`dialect_boost=false`、
`enable_markdown_filter=false`、`text_normalization=true`。方言标签仍需同时设置 `language_code`。

## Inline Tag 说明

官方 Inline Tag 最佳实践要求开启 Markdown 过滤，对应初始化参数为 `enable_markdown_filter: true`。
这是正向开关，不是旧版 V1 的 `disable_markdown_filter`；当前服务中该参数已被注释，未显式开启。
开关对照的实验记录见上述排查文档。
文本原样放入同一条 `text.content` 消息，不做 URL 编码、不拆标签，也不启用 SSML。
双向流支持的标签少于 HTTP 单向流；`[happy]`、`[sad]` 在双向支持范围内。
两种 3.0 接口均要求音色与 3.0 模型兼容；不能将此要求理解成只允许官方音色。
WebSocket 文档的 `voice_settings.similarity_boost` 明确提供了仅适用于复刻音色的参数。

标签规范：[音频情感标签 Inline Tag 最佳实践](https://docs.volcengine.com/docs/doubao-voice/audio-emotion-tag-inline-best-practices?lang=zh)。

官方协议：[双向流式语音合成（WebSocket）](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-websocket?lang=zh)。
单批完整输入的流程为 `init → ready → text → close → audio… → final(CLOSED)`。
`flush` 用于提交当前批次并继续输入文本，`final(FLUSHED)` 不能当作会话结束。
