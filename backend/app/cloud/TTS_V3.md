# TTS 3.0 文本转语音

前端只需将提交路径 `/tts/stream` 切换为 `/tts/v3`，请求参数和响应格式沿用原接口。

另提供 `/tts/stream_v3`，通过上游 WebSocket `streaming-input` 协议合成，支持同样的标签文本。

| 提交接口 | 上游协议 | 播放方式 |
| --- | --- | --- |
| `POST /tts/v3` | HTTP 流式输出 | `GET /tts?token=...&type=mp3` |
| `POST /tts/stream_v3` | WebSocket 双向流 | `GET /tts?token=...&type=mp3` |

两个版本均沿用 `text`、`speaker` 等参数和 `data.request_id` 响应，前端可直接切换提交路径。
`stream_v3` 的 HTTP 入口一次提交完整 `text`；后端依次发送 `init`、`text`、`flush`，收到 `FLUSHED` 后发送 `close`，继续接收音频直到 `CLOSED`。

## 提交任务

```http
POST /api/v1/resource/huoshan/tts/v3
Content-Type: application/json
```

```json
{
  "text": "[sad]原以为这次没机会了。[happy]刚收到通知，我们入选了！[laughs]",
  "speaker": "S_J6luyDOZ1"
}
```

`speaker` 为支持 TTS 3.0 的音色 ID。文本中的情绪、语气和非语言标签原样发送给上游。
原参数 `resource_id`、`speech_rate`、`loudness_rate` 仍可传入；当前参考的 3.0 协议不使用这三项参数。

响应沿用项目统一格式，`data.request_id` 为语音合成令牌：

```json
{
  "request_id": "tts_..."
}
```

## 获取音频

播放方式不变，使用原接口获取 MP3：

```http
GET /api/v1/resource/huoshan/tts?token=tts_...&type=mp3
```

音频为 MP3、24 kHz、64 kbps，响应类型为 `audio/mpeg`。固定使用模型 `doubao-seed-tts-3.0`。
新任务使用原音频缓存，重复播放该令牌不重复提交合成。

## 项目 Key

在 `huoshan/config.py` 中，按音色所属项目选择 API Key，前端不传 Key：

| 项目      | 环境变量                      |
|---------|---------------------------|
| default | `BYTES_TTS3_API_KEY`      |
| JS61    | `JS61_BYTES_TTS3_API_KEY` |

新增音色时，将音色加入对应项目的声音列表。环境变量配置后重启服务生效。
后台合成异常通过日志记录，并结束音频流，与原异步任务接口的调用方式一致。

## 服务内部调用

`tts_stream_v3_service` 同样支持 `submit(obj)`、`query(obj, request_id)` 和 `query_and_wait(obj, request_id)`。
`query()` 使用已有令牌启动合成并立即返回，`query_and_wait()` 则等待合成任务结束后返回。
这两种方式的令牌需提前通过 `tts_cache.create_new_request()` 创建，音频通过 `tts_cache.get_audio_bytes()` 读取。
同一令牌仍在合成时，重复启动会报冲突错误。
