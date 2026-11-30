# TTS 2.0 语音合成

提交接口：`POST /api/v1/resource/huoshan/tts/v2`。
请求参数和 `data.request_id` 响应沿用双向流接口，前端可选择 HTTP 或 WebSocket 提交路径。

另提供 `POST /api/v1/resource/huoshan/tts/stream_v2`，按照官方 WebSocket demo 的连接和会话流程合成。
两个新接口使用相同参数、响应和播放接口：

| 提交路径             | 上游协议          |
|------------------|---------------|
| `/tts/v2`        | HTTP 单向流      |
| `/tts/stream_v2` | WebSocket 双向流 |

```json
{
  "text": "你好，语音测试",
  "speaker": "zh_female_vv_uranus_bigtts",
  "resource_id": "seed-tts-2.0",
  "speech_rate": 0,
  "loudness_rate": 0
}
```

`resource_id` 可省略，默认 `seed-tts-2.0`；使用其他资源时传入音色对应的资源 ID。
语速和音量会传入上游 `audio_params`。音频固定为 MP3、24 kHz，当前不返回字幕。

收到 `data.request_id` 后，继续通过原接口获取音频：

```http
GET /api/v1/resource/huoshan/tts?token=tts_...&type=mp3
```

后端调用官方 `https://openspeech.bytedance.com/api/v3/tts/unidirectional`，逐行解析 JSON 并解码 Base64 音频。
`code=0` 表示正常数据，`code=20000000` 表示合成结束，其他非零状态按失败处理。
音频写入现有缓存，重复播放同一令牌不重复提交合成。

双向流版本使用官方 `wss://openspeech.bytedance.com/api/v3/tts/bidirection`，顺序如下：

```text
StartConnection → ConnectionStarted
StartSession → SessionStarted
TaskRequest → FinishSession → 音频数据 → SessionFinished
FinishConnection → ConnectionFinished → 关闭 WebSocket
```

双向流入口仍一次提交完整 `text`，后端不模拟逐字发送或固定延迟。
二进制消息的编解码和事件操作位于 `tts/tts_stream_v2.py`。

按音色所属项目使用 `huoshan/config.py` 中的 `api_key`，共用现有的 `BYTES_TTS3_API_KEY`、`JS61_BYTES_TTS3_API_KEY` 环境配置。
合成异常写入日志并结束音频流，与现有异步提交接口保持一致。

## 服务内部调用

`tts_stream_v2_service` 支持与旧流服务相同的调用方式：

```python
# 首次提交时分配新令牌。
result = await tts_stream_v2_service.submit(obj)

# 使用预先创建的缓存令牌启动合成，立即返回。
await tts_stream_v2_service.query(obj=obj, request_id=token)

# 使用预先创建的缓存令牌启动合成，等待任务结束。
await tts_stream_v2_service.query_and_wait(obj=obj, request_id=token)
audio = await tts_cache.get_audio_bytes(request_id=token)
```

`query()` 和 `query_and_wait()` 的令牌需提前通过 `tts_cache.create_new_request()` 创建。
上述三种方式按实际需要选择一种；同一令牌仍在合成时，重复启动会报冲突错误。
