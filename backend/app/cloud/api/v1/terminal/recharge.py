"""终端额度充值接口。"""

from fastapi import APIRouter, Request

from backend.app.cloud.schema.recharge import CreateQuotaRechargeParam, QuotaRechargeDetail
from backend.app.cloud.service.recharge_service import recharge_service
from backend.common.pagination import DependsPagination, PageData
from backend.common.response.response_schema import ResponseSchemaModel, response_base
from backend.common.security.jwt import DependsTerminalAuth
from backend.database.db import CurrentSession, CurrentSessionTransaction

router = APIRouter()


@router.get('', summary='查询额度充值订单', dependencies=[DependsTerminalAuth, DependsPagination])
async def get_quota_recharges(
        request: Request,
        db: CurrentSession,
) -> ResponseSchemaModel[PageData[QuotaRechargeDetail]]:
    page = await recharge_service.list_recharges(db, request.user.id)
    return response_base.success(data=page)


@router.post('', summary='创建额度充值订单', dependencies=[DependsTerminalAuth])
async def create_quota_recharge(
        request: Request,
        db: CurrentSessionTransaction,
        obj: CreateQuotaRechargeParam,
) -> ResponseSchemaModel[QuotaRechargeDetail]:
    data = await recharge_service.create_recharge(db, request.user.id, obj.amount_fen)
    return response_base.success(data=data)


@router.post('/notify', summary='微信充值支付回调')
async def quota_recharge_notify(
        request: Request,
        db: CurrentSessionTransaction,
) -> dict[str, str]:
    await recharge_service.confirm_recharge(db, dict(request.headers), await request.body())
    return {'code': 'SUCCESS', 'message': '成功'}
