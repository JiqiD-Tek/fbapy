# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : card.py
@Author  : OpenAI
@Date    : 2026/12/10
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, StringConstraints, field_validator

from backend.app.cloud.schema.ndef import CardNdefBytes, NdefReadSchemaBase
from backend.common.schema import SchemaBase

OpeningAudioUrl = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


def _strip_required_text(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    return value


def _strip_optional_text(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


class CardSeriesReadSchemaBase(SchemaBase):
    name: str = Field(description='卡片系列名称')
    image_url: str | None = Field(None, description='卡片系列图片地址')
    description: str | None = Field(None, description='卡片系列描述')
    status: Literal[0, 1] = Field(default=1, description='状态：0 禁用，1 启用')
    sort: int = Field(default=0, description='排序值，越小越靠前')


class CreateCardSeriesParam(SchemaBase):
    name: str = Field(min_length=1, max_length=64, description='卡片系列名称')
    image_url: str | None = Field(None, max_length=512, description='卡片系列图片地址')
    description: str | None = Field(None, max_length=500, description='卡片系列描述')
    status: Literal[0, 1] = Field(default=1, description='状态：0 禁用，1 启用')
    sort: int = Field(default=0, description='排序值，越小越靠前')

    @field_validator('name', mode='before')
    @classmethod
    def strip_name(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator('image_url', 'description', mode='before')
    @classmethod
    def strip_optional_text(cls, value: Any) -> Any:
        return _strip_optional_text(value)


class UpdateCardSeriesParam(SchemaBase):
    name: str | None = Field(None, min_length=1, max_length=64, description='卡片系列名称')
    image_url: str | None = Field(None, max_length=512, description='卡片系列图片地址')
    description: str | None = Field(None, max_length=500, description='卡片系列描述')
    status: Literal[0, 1] | None = Field(None, description='状态：0 禁用，1 启用')
    sort: int | None = Field(None, description='排序值，越小越靠前')

    @field_validator('name', mode='before')
    @classmethod
    def strip_name(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator('image_url', 'description', mode='before')
    @classmethod
    def strip_optional_text(cls, value: Any) -> Any:
        return _strip_optional_text(value)

    @field_validator('name', 'status', 'sort')
    @classmethod
    def reject_null_required_fields(cls, value: Any) -> Any:
        if value is None:
            raise ValueError('名称、状态和排序值不能为 null')
        return value


class CardSeriesInfo(CardSeriesReadSchemaBase):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: int = Field(description='卡片系列 ID')


class GetCardSeriesDetail(CardSeriesInfo):
    created_time: datetime = Field(description='创建时间')
    updated_time: datetime | None = Field(None, description='更新时间')


class CardReadSchemaBase(NdefReadSchemaBase):
    series_id: int | None = Field(None, description='卡片系列 ID')
    ndef_bytes: CardNdefBytes | None = Field(None, description='NDEF TLV 十六进制（含 FE、去除填充零，最大 128 字节）')
    name: str | None = Field(None, description='卡片名称')
    color: str | None = Field(None, description='卡片主题颜色')
    tag: str | None = Field(None, description='卡片标签')
    avatar_url: str | None = Field(None, description='卡片图片地址')
    summary: str | None = Field(None, description='卡片简介')
    opening_audio_urls: list[str] | None = Field(None, description='卡片开场白音频地址列表')
    status: Literal[0, 1] = Field(default=1, description='状态：0 禁用，1 启用')
    sort: int = Field(default=0, description='排序值，越小越靠前')
    remark: str | None = Field(None, description='备注')


class CreateCardParam(SchemaBase):
    series_id: int | None = Field(None, gt=0, description='卡片系列 ID')
    name: str = Field(min_length=1, max_length=128, description='卡片名称')
    ndef_bytes: CardNdefBytes | None = Field(None, description='NDEF TLV 十六进制（含 FE、去除填充零，最大 128 字节）')
    color: str | None = Field(None, max_length=32, description='卡片主题颜色')
    tag: str | None = Field(None, max_length=256, description='卡片标签')
    avatar_url: str | None = Field(None, max_length=512, description='卡片图片地址')
    summary: str | None = Field(None, max_length=500, description='卡片简介')
    opening_audio_urls: list[OpeningAudioUrl] | None = Field(None, description='卡片开场白音频地址列表')
    status: Literal[0, 1] = Field(default=1, description='状态：0 禁用，1 启用')
    sort: int = Field(default=0, description='排序值，越小越靠前')
    remark: str | None = Field(None, max_length=500, description='备注')

    @field_validator('name', mode='before')
    @classmethod
    def strip_required_text(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator(
        'avatar_url',
        'color',
        'tag',
        'summary',
        'remark',
        mode='before',
    )
    @classmethod
    def strip_optional_text(cls, value: Any) -> Any:
        return _strip_optional_text(value)


class UpdateCardParam(SchemaBase):
    series_id: int | None = Field(None, gt=0, description='卡片系列 ID')
    name: str | None = Field(None, min_length=1, max_length=128, description='卡片名称')
    ndef_bytes: CardNdefBytes | None = Field(None, description='NDEF TLV 十六进制（含 FE、去除填充零，最大 128 字节）')
    color: str | None = Field(None, max_length=32, description='卡片主题颜色')
    tag: str | None = Field(None, max_length=256, description='卡片标签')
    avatar_url: str | None = Field(None, max_length=512, description='卡片图片地址')
    summary: str | None = Field(None, max_length=500, description='卡片简介')
    opening_audio_urls: list[OpeningAudioUrl] | None = Field(None, description='卡片开场白音频地址列表')
    status: Literal[0, 1] | None = Field(None, description='状态：0 禁用，1 启用')
    sort: int | None = Field(None, description='排序值，越小越靠前')
    remark: str | None = Field(None, max_length=500, description='备注')

    @field_validator('name', mode='before')
    @classmethod
    def strip_required_text(cls, value: Any) -> Any:
        return _strip_required_text(value)

    @field_validator(
        'avatar_url',
        'color',
        'tag',
        'summary',
        'remark',
        mode='before',
    )
    @classmethod
    def strip_optional_text(cls, value: Any) -> Any:
        return _strip_optional_text(value)

    @field_validator('name', 'status', 'sort')
    @classmethod
    def reject_null_required_fields(cls, value: Any) -> Any:
        if value is None:
            raise ValueError('名称、状态和排序值不能为 null')
        return value


class GetCardDetail(CardReadSchemaBase):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: int = Field(description='卡片 ID')
    created_time: datetime = Field(description='创建时间')
    updated_time: datetime | None = Field(None, description='更新时间')
    series: CardSeriesInfo | None = Field(None, description='卡片所属系列')
