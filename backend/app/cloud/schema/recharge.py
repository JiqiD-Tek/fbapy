from datetime import datetime

from pydantic import ConfigDict, Field

from backend.common.schema import SchemaBase


class CreateQuotaRechargeParam(SchemaBase):
    model_config = ConfigDict(extra='forbid')
    amount_fen: int = Field(gt=0, le=2147483647, description='支付金额，单位为分')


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
