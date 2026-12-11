"""Seedance 视频生成任务的请求和响应结构。"""

import base64
import binascii

from collections import Counter
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, StringConstraints, model_validator

from backend.common.schema import SchemaBase

SeedanceTaskStatus = Literal['queued', 'running', 'cancelled', 'succeeded', 'failed', 'expired']
SeedanceContentType = Literal['text', 'image_url', 'video_url', 'audio_url', 'draft_task']
SeedanceTaskType = Literal['auto', 'reference', 'edit', 'extend']
SeedanceRatio = Literal['21:9', '16:9', '4:3', '1:1', '3:4', '9:16', 'adaptive']
SeedanceResolution = Literal['480p', '720p', '1080p', '4k']
SeedanceOutputFormat = Literal['mp4', 'mov']
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class SeedanceMediaURL(SchemaBase):
    """图片、视频或音频素材地址。"""

    model_config = ConfigDict(extra='forbid')

    url: NonEmptyText = Field(description='公网素材 URL、Base64 data URL 或方舟 asset:// 地址')

    @model_validator(mode='after')
    def validate_url(self) -> Self:
        value = self.url
        if value.startswith('asset://'):
            if not value.removeprefix('asset://').strip():
                raise ValueError('asset:// 后必须提供素材 ID')
        elif not value.startswith('data:'):
            parsed = urlsplit(value)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                raise ValueError('素材地址须为 HTTP(S)、Base64 data URL 或 asset:// 地址')
        return self


class SeedanceDraftTask(SchemaBase):
    """正式视频引用的 Draft 任务。"""

    model_config = ConfigDict(extra='forbid')

    id: NonEmptyText = Field(description='Draft 任务 ID')


class SeedanceContentItem(SchemaBase):
    """Seedance content 中的一项文本或多模态素材。"""

    model_config = ConfigDict(extra='forbid')

    type: SeedanceContentType
    text: str | None = None
    image_url: SeedanceMediaURL | None = None
    video_url: SeedanceMediaURL | None = None
    audio_url: SeedanceMediaURL | None = None
    draft_task: SeedanceDraftTask | None = None
    role: Literal['first_frame', 'last_frame', 'reference_image', 'reference_video', 'reference_audio'] | None = None

    @model_validator(mode='after')
    def validate_content(self) -> Self:
        fields = {
            'text': self.text,
            'image_url': self.image_url,
            'video_url': self.video_url,
            'audio_url': self.audio_url,
            'draft_task': self.draft_task,
        }
        if fields[self.type] is None:
            raise ValueError(f'type={self.type} 必须提供对应内容')
        if sum(value is not None for value in fields.values()) != 1:
            raise ValueError('一项 content 只能包含一种内容类型')
        if self.type == 'text':
            self.text = self.text.strip() if self.text else self.text
            if not self.text:
                raise ValueError('文本内容不能为空')
        allowed_roles = {
            'text': {None}, 'draft_task': {None},
            'image_url': {'first_frame', 'last_frame', 'reference_image'},
            'video_url': {'reference_video'}, 'audio_url': {'reference_audio'},
        }
        if self.role not in allowed_roles[self.type]:
            raise ValueError(f'type={self.type} 的 role 不正确')
        if self.type in ('image_url', 'video_url', 'audio_url'):
            url = fields[self.type].url
            if url.startswith('data:'):
                self._validate_base64(url)
        return self

    def _validate_base64(self, url: str) -> None:
        """校验可内联的图片和音频；视频须使用 URL 或素材 ID。"""
        header, _, encoded = url.partition(',')
        allowed = (
            {f'data:image/{kind};base64' for kind in ('jpeg', 'png', 'webp', 'bmp', 'tiff', 'gif', 'heic', 'heif')}
            if self.type == 'image_url' else {'data:audio/wav;base64', 'data:audio/mp3;base64', 'data:audio/mpeg;base64'}
        )
        if self.type == 'video_url' or header not in allowed:
            raise ValueError('素材 Base64 格式与类型不匹配，视频不支持 Base64')
        limit = (30 if self.type == 'image_url' else 15) * 1024 * 1024
        if len(encoded) > 4 * ((limit + 2) // 3):
            raise ValueError('Base64 素材超过大小限制')
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError('素材 Base64 数据无效') from exc
        if not decoded or len(decoded) > limit:
            raise ValueError('素材内容不能为空或超过大小限制')


class SeedanceTool(SchemaBase):
    model_config = ConfigDict(extra='forbid')

    type: Literal['web_search']


class SeedanceCreateTaskParam(SchemaBase):
    """创建 Seedance 视频任务参数。"""

    model_config = ConfigDict(extra='forbid')

    model: NonEmptyText | None = Field(None, description='模型 ID 或 ep- 推理接入点')
    content: list[SeedanceContentItem] = Field(min_length=1, max_length=51, description='文本和参考素材')
    callback_url: NonEmptyText | None = Field(None, description='任务完成回调地址')
    return_last_frame: bool | None = None
    service_tier: str | None = Field(None, min_length=1, max_length=32)
    execution_expires_after: int | None = Field(None, ge=0)
    generate_audio: bool | None = None
    camera_fixed: bool | None = None
    watermark: bool | None = None
    seed: int | None = None
    resolution: SeedanceResolution | None = None
    ratio: SeedanceRatio | None = None
    duration: int | None = Field(None, ge=-1, le=30, description='视频时长，支持 4～30 秒或 -1')
    priority: int | None = None
    draft: bool | None = None
    optimize_prompt: bool | None = None
    omni_reference_task_type: SeedanceTaskType | None = None
    output_format: SeedanceOutputFormat | None = None
    safety_identifier: str | None = Field(None, min_length=1, max_length=256)
    tools: list[SeedanceTool] | None = Field(None, max_length=1)

    @model_validator(mode='after')
    def validate_task_constraints(self) -> Self:
        if self.duration is not None and self.duration != -1 and not 4 <= self.duration <= 30:
            raise ValueError('视频时长须为 4～30 秒或 -1')
        if self.callback_url:
            parsed = urlsplit(self.callback_url)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                raise ValueError('callback_url 须为 HTTP(S) 地址')
        counts = Counter(item.type for item in self.content)
        if counts['draft_task']:
            if len(self.content) != 1 or self.draft:
                raise ValueError('正式视频只允许引用一个 draft_task，且不能同时开启 draft')
            if any(getattr(self, name) is not None for name in (
                'duration', 'ratio', 'generate_audio', 'omni_reference_task_type', 'seed',
            )):
                raise ValueError('引用 Draft 时不能重新传入时长、宽高比、音频、任务类型或种子')
            if self.resolution not in ('1080p', '4k'):
                raise ValueError('基于 Draft 生成正式视频时，resolution 须为 1080p 或 4k')
            return self
        if not counts['text']:
            raise ValueError('生成视频必须提供文本提示词')
        for kind, limit in (('image_url', 30), ('video_url', 10), ('audio_url', 10)):
            if counts[kind] > limit:
                raise ValueError(f'{kind} 素材数量不能超过 {limit}')
        roles = {item.role for item in self.content if item.role}
        has_first_or_last = bool(roles & {'first_frame', 'last_frame'})
        if has_first_or_last:
            frame_counts = Counter(item.role for item in self.content)
            if frame_counts['first_frame'] != 1 or frame_counts['last_frame'] > 1:
                raise ValueError('首帧任务须有且只有一张 first_frame，last_frame 最多一张')
            if roles - {'first_frame', 'last_frame'}:
                raise ValueError('首帧或首尾帧任务不能混用全模态参考素材')
            if self.omni_reference_task_type is not None:
                raise ValueError('首帧或首尾帧任务不能指定全模态任务类型')
        if has_first_or_last and self.ratio not in (None, 'adaptive'):
            raise ValueError(
                '首帧或首尾帧任务的 ratio 必须为 adaptive 或不传；'
                '要指定 9:16 等固定比例，请使用 role=reference_image 并设置 omni_reference_task_type=reference；'
                '若必须保持首帧，请先将图片处理为目标比例后使用 adaptive'
            )
        if self.omni_reference_task_type in ('edit', 'extend'):
            if not any(item.type == 'video_url' and item.role == 'reference_video' for item in self.content):
                raise ValueError('edit/extend 任务必须包含 role=reference_video 的视频')
            if self.ratio not in (None, 'adaptive'):
                raise ValueError('edit/extend 任务的 ratio 必须为 adaptive')
        if self.omni_reference_task_type == 'edit' and self.duration not in (None, -1):
            raise ValueError('edit 任务的 duration 必须为 -1')
        if self.omni_reference_task_type and not roles & {'reference_image', 'reference_video', 'reference_audio'}:
            raise ValueError('全模态任务必须包含至少一个参考素材')
        if self.draft:
            if self.resolution not in (None, '480p'):
                raise ValueError('Draft 任务只支持 480p 分辨率')
            self.resolution = '480p'
        return self

    def validate_model_constraints(self, model: str) -> None:
        """已知 Flash 模型的限制；ep- 接入点的实际模型约束由方舟校验。"""
        if 'seedance-2-5-flash' in model:
            if self.draft or any(item.type == 'draft_task' for item in self.content):
                raise ValueError('Seedance 2.5 Flash 不支持 Draft 模式')
            if self.resolution in ('1080p', '4k'):
                raise ValueError('Seedance 2.5 Flash 仅支持 480p、720p')
            counts = Counter(item.type for item in self.content)
            if counts['image_url'] > 10 or counts['video_url'] > 5 or counts['audio_url'] > 5:
                raise ValueError('Seedance 2.5 Flash 最多支持 10 张图、5 个视频和 5 段音频')


class SeedanceTaskError(SchemaBase):
    code: str
    message: str


class SeedanceTaskContent(SchemaBase):
    video_url: str | None = None
    file_url: str | None = None
    last_frame_url: str | None = None


class SeedanceCreateTaskResult(SchemaBase):
    """任务创建成功；后续使用 id 查询处理结果。"""

    id: NonEmptyText
    model: str | None = None
    request_id: str | None = None


class SeedanceTaskResult(SeedanceCreateTaskResult):
    """任务快照；异步失败通过 status 和 error 返回。"""

    status: SeedanceTaskStatus
    error: SeedanceTaskError | None = None
    content: SeedanceTaskContent | None = None
    usage: dict[str, Any] | None = None
    created_at: int | None = None
    updated_at: int | None = None
    seed: int | None = None
    resolution: str | None = None
    ratio: str | None = None
    duration: float | None = None
    output_format: str | None = None
    generate_audio: bool | None = None
    draft: bool | None = None
    draft_task_id: str | None = None

    @model_validator(mode='after')
    def validate_completed_task(self) -> Self:
        if self.status == 'succeeded' and not (self.content and self.content.video_url):
            raise ValueError('成功的视频任务缺少 video_url')
        return self
