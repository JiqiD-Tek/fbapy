"""Seedream 5.5 文生图、图生图参数与返回结构。"""

import base64
import binascii
import re

from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator

from backend.common.schema import SchemaBase

MAX_IMAGE_BYTES = 30 * 1024 * 1024


def _validate_image(value: str) -> str:
    if value.startswith('data:'):
        header, separator, encoded = value.partition(',')
        if not separator or header not in {
            f'data:image/{extension};base64'
            for extension in ('jpeg', 'png', 'webp', 'bmp', 'tiff', 'gif', 'heic', 'heif')
        }:
            raise ValueError('参考图须使用 data:image/<小写格式>;base64,<图片数据>')
        if len(encoded) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
            raise ValueError('单张参考图不能超过 30 MB')
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError('参考图 Base64 数据无效') from exc
        if not decoded or len(decoded) > MAX_IMAGE_BYTES:
            raise ValueError('参考图内容不能为空，且不能超过 30 MB')
    else:
        parsed = urlsplit(value)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            raise ValueError('参考图须为可访问的 HTTP(S) URL 或 Base64 data URL')
    return value


SeedreamImageInput = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(_validate_image)
]


class SeedreamTextToImageParam(SchemaBase):
    model_config = ConfigDict(extra='forbid')

    prompt: str = Field(min_length=1, description='图片生成或编辑提示词')
    model: str | None = Field(None, min_length=1, description='模型 ID 或 ep- 推理接入点，留空使用服务端默认模型')
    size: str = Field('2K', description='1K、1.5K、2K，或宽x高，例如 1536x1024')
    output_format: Literal['png', 'jpeg'] = Field('png', description='输出图片格式')
    background: Literal['auto', 'transparent', 'opaque'] = Field('auto', description='透明背景必须使用 png')
    response_format: Literal['url', 'b64_json'] = Field('url', description='返回临时图片 URL 或 Base64 数据')
    watermark: bool = Field(True, description='是否添加 AI 生成水印')

    @field_validator('prompt', 'model', 'size', mode='before')
    @classmethod
    def strip_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator('size')
    @classmethod
    def validate_size(cls, value: str) -> str:
        if value in ('1K', '1.5K', '2K'):
            return value
        match = re.fullmatch(r'([1-9]\d{0,4})x([1-9]\d{0,4})', value)
        if match is None:
            raise ValueError('size 须为 1K、1.5K、2K 或宽x高')
        width, height = map(int, match.groups())
        if not 1280 * 720 <= width * height <= 2880 * 2880:
            raise ValueError('输出总像素须在 1280×720 至 2880×2880 之间')
        if not 1 / 16 <= width / height <= 16:
            raise ValueError('图片宽高比须在 1/16 至 16 之间')
        return value

    @model_validator(mode='after')
    def validate_transparency(self) -> Self:
        if self.background == 'transparent' and self.output_format != 'png':
            raise ValueError('透明背景 background=transparent 必须搭配 output_format=png')
        return self


class SeedreamImageToImageParam(SeedreamTextToImageParam):
    image: SeedreamImageInput | Annotated[list[SeedreamImageInput], Field(min_length=1, max_length=10)] = Field(
        description='单张参考图或 1～10 张参考图；支持图片 URL 和 Base64 data URL',
    )


class SeedreamImageError(SchemaBase):
    code: str | None = None
    message: str | None = None


class SeedreamImage(SchemaBase):
    url: str | None = Field(None, description='临时图片下载链接，方舟通常保留 24 小时')
    b64_json: str | None = Field(None, description='Base64 编码图片数据')
    size: str | None = Field(None, description='实际输出图片尺寸')
    error: SeedreamImageError | None = Field(None, description='单张图片生成失败信息')

    @model_validator(mode='after')
    def validate_content(self) -> Self:
        if not self.url and not self.b64_json and self.error is None:
            raise ValueError('图片结果缺少 url、b64_json 或 error')
        return self


class SeedreamResult(SchemaBase):
    model: str = Field(description='实际调用的模型或推理接入点')
    created: int | None = Field(None, description='上游响应时间戳')
    data: list[SeedreamImage] = Field(min_length=1, description='图片结果列表')
    usage: dict[str, Any] | None = Field(None, description='上游用量统计')
    request_id: str | None = Field(None, description='方舟请求标识，用于排查问题')
