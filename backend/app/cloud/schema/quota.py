from datetime import datetime
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StringConstraints, model_validator

from backend.app.cloud.schema.device.device_chat import DeviceChatContent
from backend.common.schema import SchemaBase

DeviceUsageEventType = Literal['CHAT', 'STORY']
EventKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


class UpdateDeviceUsageParam(SchemaBase):
    model_config = ConfigDict(extra='forbid')
    event_type: DeviceUsageEventType
    event_key: EventKey = Field(description='本轮对话或故事的唯一标识，同一轮重试沿用原值')
    quota_user_id: int = Field(gt=0, description='本次使用开始时查询到的用户 ID，结算时按该用户扣费')
    asr_seconds: int = Field(ge=0)
    asr_characters: int = Field(ge=0)
    tts_characters: int = Field(ge=0)
    content: DeviceChatContent | None = Field(None, description='对话结算时上报本轮聊天内容')

    @model_validator(mode='after')
    def validate_usage(self) -> 'UpdateDeviceUsageParam':
        if not any((self.asr_seconds, self.asr_characters, self.tts_characters)):
            raise ValueError('结算用量必须大于零')
        if (self.content is not None) != (self.event_type == 'CHAT'):
            raise ValueError('CHAT 结算必须提供 content，STORY 结算应省略 content')
        return self


class QuotaUser(SchemaBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    nickname: str | None = None
    avatar: str | None = None


class DeviceUsageQuotaResult(SchemaBase):
    did: str
    user: QuotaUser
    balance_quantity: int = Field(ge=0, description='当前可用额度')


class UserQuotaDetail(SchemaBase):
    model_config = ConfigDict(from_attributes=True)
    user_id: int
    balance_quantity: int = Field(ge=0, description='当前可用额度')


class QuotaChangeDetail(SchemaBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    change_type: str
    business_key: str
    quantity_delta: int
    balance_after: int
    did: str | None = None
    usage_metrics: dict[str, int] | None = None
    remark: str | None = None
    created_time: datetime
