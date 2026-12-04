from datetime import datetime
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StringConstraints, model_validator

from backend.app.cloud.schema.user import GetUserInfoDetail
from backend.common.schema import SchemaBase

DeviceUsageEventType = Literal['CHAT', 'STORY']


class UpdateDeviceUsageParam(SchemaBase):
    model_config = ConfigDict(extra='forbid')
    event_type: DeviceUsageEventType
    event_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    asr_seconds: int = Field(ge=0)
    asr_characters: int = Field(ge=0)
    tts_characters: int = Field(ge=0)

    @model_validator(mode='after')
    def validate_usage(self) -> 'UpdateDeviceUsageParam':
        if self.asr_seconds == 0 and self.asr_characters == 0 and self.tts_characters == 0:
            raise ValueError('Usage values cannot all be zero')
        return self


class DeviceUsageQuotaResult(SchemaBase):
    did: str
    quota_user: GetUserInfoDetail | None = None
    balance_quantity: int | None = Field(None, ge=0)
    frozen_quantity: int | None = Field(None, ge=0)
    available_quantity: int | None = Field(None, ge=0)


class UserQuotaDetail(SchemaBase):
    model_config = ConfigDict(from_attributes=True)
    user_id: int
    balance_quantity: int = Field(ge=0)
    frozen_quantity: int = Field(ge=0)
    available_quantity: int = Field(ge=0)


class CreateQuotaRechargeParam(SchemaBase):
    description: str = Field(min_length=1, max_length=128)
    amount_fen: int = Field(gt=0)
    credit_quantity: int = Field(gt=0)


class QuotaRechargeDetail(SchemaBase):
    model_config = ConfigDict(from_attributes=True)
    recharge_no: str
    description: str
    amount_fen: int
    credit_quantity: int
    status: str
    prepay_id: str | None = None
    paid_time: datetime | None = None
    created_time: datetime
    pay_params: dict[str, str] | None = None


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
