# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : usage.py
@Author  : OpenAI
@Date    : 2026/04/23
"""

from datetime import datetime
from typing import Any

from pydantic import Field, field_serializer

from backend.common.schema import SchemaBase
from backend.utils.timezone import timezone


class MongoEventDetail(SchemaBase):
    """MongoDB 事件详情。"""

    created_time: datetime = Field(description='事件记录创建时间，精确到秒')
    toy_ids: list[int] = Field(default_factory=list, description='关联的玩偶 ID 列表，未上报时为空数组')
    did: str | None = Field(None, description='设备 DID')
    service: str | None = Field(None, description='服务来源')
    topic: str | None = Field(None, description='MQTT 主题')
    payload: str | None = Field(None, description='事件负载')

    @field_serializer('created_time')
    def serialize_created_time(self, value: datetime) -> str:
        """与聊天接口保持一致，按项目时区返回精确到秒的时间。"""
        if value.tzinfo is not None:
            value = timezone.from_datetime(value)
        return value.strftime('%Y-%m-%d %H:%M:%S')


class MongoUsageDetail(SchemaBase):
    """MongoDB 使用记录。"""

    enabled: bool = Field(description='MongoDB 是否启用')
    ready: bool = Field(description='MongoDB 是否已就绪')
    error: str | None = Field(None, description='MongoDB 查询错误')
    items: list[MongoEventDetail] = Field(default_factory=list, description='MongoDB 事件列表')


class VikingMemorySectionDetail(SchemaBase):
    """一段 Viking 记忆数据。"""

    enabled: bool = Field(description='Viking Memory 是否启用')
    error: str | None = Field(None, description='Viking Memory 查询错误')
    raw: dict[str, Any] = Field(default_factory=dict, description='原始返回结果')
    text: str = Field('', description='格式化后的文本结果')


class VikingUsageDetail(SchemaBase):
    """Viking 使用相关记忆。"""

    enabled: bool = Field(description='Viking Memory 是否启用')
    events: VikingMemorySectionDetail = Field(description='事件记忆')
    profiles: VikingMemorySectionDetail = Field(description='画像记忆')
