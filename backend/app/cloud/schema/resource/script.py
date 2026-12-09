# -*- coding: UTF-8 -*-
"""剧本数据结构。"""

from datetime import datetime
from enum import IntEnum
from typing import Annotated, Any

from pydantic import ConfigDict, Field, field_validator

from backend.common.schema import SchemaBase

PositiveToyId = Annotated[int, Field(gt=0)]


class ScriptResourceType(IntEnum):
    NORMAL = 0
    EASTER_EGG = 1


def _normalize_content_types(value: list[int] | None) -> list[int] | None:
    if value is None:
        return None
    normalized = sorted(dict.fromkeys(int(content_type) for content_type in value))
    if not normalized:
        raise ValueError('内容类型列表不能为空')
    if any(content_type < 1 or content_type > 5 for content_type in normalized):
        raise ValueError('内容类型必须是 1 到 5')
    return normalized


def _strip_required_text(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _strip_optional_text(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip() or None
    return value


def _normalize_favorite_flag(value: Any) -> Any:
    return 0 if value is None else value


class ScriptLine(SchemaBase):
    toy_id: int = Field(gt=0, description='玩偶 ID')
    text: str = Field(min_length=1, description='台词内容')
    start_at: str | None = Field(None, description='开始时间')
    end_at: str | None = Field(None, description='结束时间')

    @field_validator('text', mode='before')
    @classmethod
    def strip_text(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator('start_at', 'end_at', mode='before')
    @classmethod
    def strip_time(cls, value: Any) -> Any:
        return _strip_optional_text(value)


class ScriptSchemaBase(SchemaBase):
    album_id: int | None = Field(None, gt=0, description='剧本专辑 ID，NULL 表示不属于专辑')
    title: str = Field(min_length=1, max_length=256, description='剧本标题')
    resource_type: ScriptResourceType = Field(
        default=ScriptResourceType.NORMAL, description='资源类型：0 普通资源，1 彩蛋资源',
    )
    scene: str | None = Field(None, min_length=1, max_length=32,
                              description='场景标识，如 story、feihualing；NULL 表示未指定')
    content_types: list[int] | None = Field(None, min_length=1,
                                            description='内容类型列表：1 语言，2 科学，3 社会，4 艺术，5 健康')
    content: list[ScriptLine] = Field(min_length=1, description='剧本台词内容')
    toy_ids: list[PositiveToyId] | None = Field(
        description='关联玩偶 ID 列表，保存时去重排序并合入台词中的玩偶，未传时从台词提取',
        )
    baby_id: int | None = Field(None, gt=0, description='宝宝 ID，NULL 表示平台剧本')
    favorite: int = Field(default=0, ge=0, le=1, description='是否收藏：0 否，1 是')
    version: int = Field(default=1, ge=1, description='版本号')
    summary: str | None = Field(None, max_length=1000, description='剧本摘要')
    cover_url: str | None = Field(None, max_length=512, description='剧本封面地址')
    author: str | None = Field(None, max_length=128, description='作者')
    play_url: str | None = Field(None, max_length=1000, description='播放地址')
    duration: int = Field(default=0, ge=0, description='时长（秒）')
    track_no: int = Field(default=0, ge=0, description='专辑内曲目序号')
    status: int = Field(default=0, ge=0, le=2, description='状态：0 草稿，1 启用，2 禁用')
    remark: str | None = Field(None, max_length=500, description='备注')

    @field_validator('content_types')
    @classmethod
    def normalize_content_types(cls, value: list[int] | None) -> list[int] | None:
        return _normalize_content_types(value)

    @field_validator('favorite', mode='before')
    @classmethod
    def normalize_favorite(cls, value: Any) -> Any:
        return _normalize_favorite_flag(value)


class CreateScriptParam(ScriptSchemaBase):
    pass


class UpdateScriptFavoriteParam(SchemaBase):
    baby_id: int = Field(gt=0, description='宝宝 ID')
    favorite: int = Field(ge=0, le=1, description='是否收藏：0 否，1 是')

    @field_validator('favorite', mode='before')
    @classmethod
    def normalize_favorite(cls, value: Any) -> Any:
        return _normalize_favorite_flag(value)


class UpdateScriptParam(SchemaBase):
    album_id: int | None = Field(None, gt=0, description='剧本专辑 ID，NULL 表示不属于专辑')
    baby_id: int | None = Field(None, gt=0, description='宝宝 ID，NULL 表示平台剧本')
    resource_type: ScriptResourceType | None = Field(None, description='资源类型：0 普通资源，1 彩蛋资源')
    scene: str | None = Field(None, min_length=1, max_length=32,
                              description='场景标识，如 story、feihualing；传 NULL 清除场景')
    favorite: int | None = Field(None, ge=0, le=1, description='是否收藏：0 否，1 是')
    title: str | None = Field(None, min_length=1, max_length=256, description='剧本标题')
    content_types: list[int] | None = Field(None, min_length=1,
                                            description='内容类型列表：1 语言，2 科学，3 社会，4 艺术，5 健康')
    version: int | None = Field(None, ge=1, description='版本号')
    summary: str | None = Field(None, max_length=1000, description='剧本摘要')
    cover_url: str | None = Field(None, max_length=512, description='剧本封面地址')
    author: str | None = Field(None, max_length=128, description='作者')
    play_url: str | None = Field(None, max_length=1000, description='播放地址')
    duration: int | None = Field(None, ge=0, description='时长（秒）')
    track_no: int | None = Field(None, ge=0, description='专辑内曲目序号')
    content: list[ScriptLine] | None = Field(None, min_length=1, description='剧本台词内容')
    toy_ids: list[PositiveToyId] | None = Field(None, description='关联玩偶 ID 列表，保存时合入台词中的玩偶')
    status: int | None = Field(None, ge=0, le=2, description='状态：0 草稿，1 启用，2 禁用')
    remark: str | None = Field(None, max_length=500, description='备注')

    @field_validator('resource_type', 'content', 'toy_ids', 'version', 'duration', 'track_no', 'status')
    @classmethod
    def reject_null_required_fields(cls, value: Any) -> Any:
        if value is None:
            raise ValueError('字段不能为空')
        return value

    @field_validator('content_types')
    @classmethod
    def normalize_content_types(cls, value: list[int] | None) -> list[int] | None:
        return _normalize_content_types(value)

    @field_validator('favorite', mode='before')
    @classmethod
    def normalize_favorite(cls, value: Any) -> Any:
        return _normalize_favorite_flag(value)


class GetScriptDetail(ScriptSchemaBase):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    # 兼容迁移前的历史剧本；创建剧本时仍要求填写专辑 ID。
    album_id: int | None = Field(None, description='剧本专辑 ID')
    duration: int | None = Field(None, description='时长（秒）')
    track_no: int | None = Field(None, description='专辑内曲目序号')
    id: int = Field(description='剧本 ID')
    created_time: datetime = Field(description='创建时间')
    updated_time: datetime | None = Field(None, description='更新时间')
