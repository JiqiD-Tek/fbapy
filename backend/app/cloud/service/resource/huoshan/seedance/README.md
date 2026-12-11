# Seedance 2.5 视频生成

参考 Seedream 模块，通过官方 `arkruntime.AsyncArk` SDK 调用方舟视频任务接口。
服务负责创建和查询任务；脚本负责轮询，不增加数据库表、后台任务或自动下载。

## 配置

在 `backend/.env` 中配置，复用方舟 API Key 和基础地址：

```dotenv
DOUBAO_API_KEY='具备 Seedance 模型权限的方舟 API Key'
DOUBAO_BASE_URL='https://ark.cn-beijing.volces.com/api/v3'
SEEDANCE_MODEL='doubao-seedance-2-5-260628'
```

请求中的 `model` 可覆盖默认模型，包括 `doubao-seedance-2-5-flash-261115` 或 `ep-...` 推理接入点。
使用模型前须在方舟开通相应权限。单次创建或查询请求的超时为 60 秒。

## API

### 上传图片参考素材

`POST /api/v1/resource/huoshan/seedance/upload`

使用 `multipart/form-data`，字段名为 `file`。接口限制沿用项目图片配置，默认支持 jpg、jpeg、png、gif、webp，
最大 5 MB。上传完成后返回的 `data.url` 可直接作为创建任务时 `image_url.url` 的值。

图片按扩展名归类保存，例如 PNG 图片路径为 `cloud/png/20261211/202612111732_c2a763.png`。

### 创建任务

`POST /api/v1/resource/huoshan/seedance/tasks`

```json
{
  "content": [
    {
      "type": "text",
      "text": "绘本风格的小狐狸在花园追逐蝴蝶，无字幕"
    }
  ],
  "resolution": "720p",
  "ratio": "16:9",
  "duration": 5,
  "generate_audio": true,
  "watermark": true
}
```

返回项目标准响应，任务 ID 位于 `data.id`。创建成功只代表任务已受理，须继续查询状态。

### 查询任务

`GET /api/v1/resource/huoshan/seedance/tasks/{task_id}`

状态包括 `queued`、`running`、`succeeded`、`failed`、`cancelled`、`expired`。
成功时从 `data.content.video_url` 获取视频；请求了 `return_last_frame=true` 时可从
`data.content.last_frame_url` 获取尾帧。`usage` 保留上游用量统计。

异步失败会正常返回 `status=failed`，具体原因位于 `error.code`、`error.message`，
包括 `InvalidParameter.TaskTypeMismatch` 和 `InvalidParameter.TaskTypeConstraint`。
接口调用失败会映射为项目异常，并保留上游错误码和请求标识；不自动重试创建请求。

## 参考素材和任务类型

`content` 的结构与方舟一致；一项只包含与 `type` 对应的内容字段：

| 类型   | 内容示例                                                                              | role              |
|------|-----------------------------------------------------------------------------------|-------------------|
| 文本   | `{"type":"text","text":"画面描述"}`                                                   | 不传                |
| 首帧图片 | `{"type":"image_url","image_url":{"url":"https://..."},"role":"first_frame"}`     | `first_frame`     |
| 尾帧图片 | 同上                                                                                | `last_frame`      |
| 参考图片 | 同上                                                                                | `reference_image` |
| 参考视频 | `{"type":"video_url","video_url":{"url":"https://..."},"role":"reference_video"}` | `reference_video` |
| 参考音频 | `{"type":"audio_url","audio_url":{"url":"https://..."},"role":"reference_audio"}` | `reference_audio` |

图片支持公网 URL、Base64 data URL、`asset://...`；视频支持 URL、素材 ID；音频支持 URL、
Base64 data URL、素材 ID。Base64 图片最大 30 MB，音频最大 15 MB，整个请求体最大 64 MB。
URL 素材的真实时长、尺寸、编码及可访问性由方舟校验，服务端不预下载素材。

| 场景     | 参数约束                                                                       |
|--------|----------------------------------------------------------------------------|
| 文生视频   | 提供文本，时长 4～30 秒或 `-1`                                                       |
| 首帧/首尾帧 | 一张首帧、最多一张尾帧，`ratio=adaptive` 或不传；不能混用全模态参考素材                               |
| 全模态参考  | 传参考素材，`omni_reference_task_type=reference` 或 `auto`，可显式指定 `ratio=9:16` 等比例 |
| 视频编辑   | `omni_reference_task_type=edit`，必须有参考视频，`ratio=adaptive`、`duration=-1` 或不传 |
| 视频延长   | `omni_reference_task_type=extend`，必须有参考视频，`ratio=adaptive` 或不传             |

编辑和延长的提示词须明确表达对应意图，例如“编辑视频：删除 @视频1 中的行人”或“向后延长 @视频1”。
`auto` 由模型判断实际任务，推荐 `ratio=adaptive`、`duration=-1`。

### 图片生成 9:16 竖屏视频

显式指定比例时使用参考图模式：

```json
{
  "content": [
    {
      "type": "text",
      "text": "参考图中的人物自然活动，微风吹动头发，无字幕"
    },
    {
      "type": "image_url",
      "image_url": {
        "url": "https://example.com/reference.png"
      },
      "role": "reference_image"
    }
  ],
  "omni_reference_task_type": "reference",
  "ratio": "9:16",
  "resolution": "720p",
  "duration": 5
}
```

`backend/scripts/seedance_image_to_video.py` 默认采用以上模式。图片用于参考，不保证成为视频的严格第一帧。
如果必须以指定图片作为第一帧，先将图片裁剪或扩展成 9:16，再使用 `role=first_frame`、`ratio=adaptive`。

Seedance 2.5 最多 30 张图、10 个视频、10 段音频；Flash 最多 10 张图、5 个视频、5 段音频。
Flash 只支持 480p、720p，不支持 Draft。模型名为 `ep-...` 时，实际模型的能力限制由方舟校验。

## Draft 与输出规格

设置 `draft=true` 创建样片，未指定分辨率时会补为 `480p`。
正式视频引用样片时，请保持原模型，仅传 Draft 引用与正式输出参数，例如：

```json
{
  "model": "doubao-seedance-2-5-260628",
  "content": [
    {
      "type": "draft_task",
      "draft_task": {
        "id": "DRAFT_TASK_ID"
      }
    }
  ],
  "resolution": "1080p",
  "output_format": "mov",
  "watermark": true
}
```

引用 Draft 时禁止重新传入文本、素材、时长、比例、音频开关、任务类型或种子。
正式输出分辨率须为 `1080p` 或 `4k`。Draft 有效期、是否成功及模型一致性由方舟校验。

`output_format` 支持 `mp4`、`mov`；`resolution` 支持 `480p`、`720p`、`1080p`、`4k`。
`tools=[{"type":"web_search"}]` 可启用模型的联网搜索能力。
`callback_url` 仅透传给方舟，此模块不创建回调接收接口。

视频链接按上游规则临时保存，当前文档约定 24 小时，需长期保存请及时下载转存。

## 运行脚本

在项目根目录运行，提示词和素材地址集中在各脚本 `main()` 开头：

```powershell
.venv\Scripts\python -m backend.scripts.seedance_text_to_video
.venv\Scripts\python -m backend.scripts.seedance_image_to_video
```

两个脚本均打印任务 ID，每 10 秒查询一次，最多等待 30 分钟；成功时打印最终视频 URL，
失败、取消、过期或超时时以非零退出码结束。超时不会重新创建任务，可使用已打印的 ID 继续查询。
