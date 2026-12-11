# Seedream 5.5 图片生成

默认模型：`doubao-seedream-5-5-261028`。使用官方 `arkruntime.AsyncArk` SDK 调用方舟 `/images/generations`，提供文生图、单图编辑和最多 10 张参考图融合。

## 配置

在 `backend/.env` 中配置：

```dotenv
DOUBAO_API_KEY='具备 Seedream 模型权限的方舟 API Key'
DOUBAO_BASE_URL='https://ark.cn-beijing.volces.com/api/v3'
SEEDREAM_MODEL='doubao-seedream-5-5-261028'
```

请求也可用 `model` 指定模型或 `ep-...` 推理接入点。接口使用项目 JWT 鉴权。生成超时固定为服务类中的 `TIMEOUT_SECONDS = 180.0`。

## 文生图

`POST /api/v1/resource/huoshan/seedream/text-to-image`

```json
{
  "prompt": "儿童绘本风格的孙悟空，独立完整角色，透明背景",
  "size": "2K",
  "output_format": "png",
  "background": "transparent",
  "response_format": "url",
  "watermark": true
}
```

## 图生图

`POST /api/v1/resource/huoshan/seedream/image-to-image`

```json
{
  "prompt": "把参考图中的人物改成绘本插画，保留人物特征和姿态",
  "image": "https://example.com/reference.png",
  "size": "2K",
  "output_format": "png",
  "background": "opaque"
}
```

多参考图将 `image` 改为 1～10 个字符串组成的数组。也可传 `data:image/png;base64,...`；支持 jpeg、png、webp、bmp、tiff、gif、heic、heif，每张最大 30 MB。URL 图片的文件大小、尺寸及可访问性由方舟校验，服务端不预下载参考图。

多轮编辑时，把上一轮 `data.data[0].url` 作为下一轮的 `image`。需要保留人物与布局时，在提示词中说明保持项，并优先使用 `background: "opaque"`。

## 参数与结果

- `size`：`1K`、`1.5K`、`2K`（默认），或 `1536x1024` 等像素尺寸。自定义尺寸总像素在 1280×720 至 2880×2880 之间，宽高比在 1/16 至 16 之间。
- `output_format`：`png`（默认）、`jpeg`。
- `background`：`auto`（默认）、`transparent`、`opaque`；透明背景必须使用 PNG。
- `response_format`：`url`（默认）或 `b64_json`。
- `watermark`：默认 `true`。

返回遵循项目的 `code`、`msg`、`data` 格式，例如：

```json
{
  "code": 200,
  "msg": "请求成功",
  "data": {
    "model": "doubao-seedream-5-5-261028",
    "created": 1796980000,
    "data": [{"url": "https://example.com/result.png", "size": "2048x2048"}],
    "usage": {"generated_images": 1},
    "request_id": "provider-request-id"
  }
}
```

图片 URL 通常仅保留 24 小时，需要长期保存时及时下载转存。选择 `b64_json` 时，图片位于同一列表项的 `b64_json` 字段。

服务会映射参数错误、方舟鉴权错误、限流、网络异常和生成超时；保留上游错误码与请求标识便于定位。不自动重试生成请求，避免重复生成与计费。一次响应中若部分图片失败，可从各项的 `error` 查看失败信息。

## Python 调用

项目内可直接运行文生图脚本，修改 `main()` 中的 `prompt` 后生成图片并打印最终链接：

```bash
python -m backend.scripts.seedream_text_to_image
```

项目内可直接运行图生图脚本，使用指定参考图地址并打印最终图片链接：

```bash
python -m backend.scripts.seedream_image_to_image
```

```python
from backend.app.cloud.service.resource.huoshan.seedream import (
    SeedreamImageToImageParam,
    SeedreamTextToImageParam,
    seedream_service,
)

# 在异步函数中调用
result = await seedream_service.text_to_image(SeedreamTextToImageParam(prompt='一只绘本风格的小狐狸'))
edited = await seedream_service.image_to_image(
    SeedreamImageToImageParam(
        prompt='改成透明背景贴纸，保留狐狸造型',
        image=result.data[0].url,
        background='transparent',
    )
)
```
