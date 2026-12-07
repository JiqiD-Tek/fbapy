"""终端额度充值接口。"""

from fastapi import APIRouter, BackgroundTasks, Request

from backend.app.cloud.schema.recharge import CreateQuotaRechargeParam, QuotaRechargeDetail
from backend.app.cloud.service.recharge_service import recharge_service
from backend.common.pagination import DependsPagination, PageData
from backend.common.response.response_schema import ResponseSchemaModel, response_base
from backend.common.security.jwt import DependsTerminalAuth
from backend.database.db import CurrentSession, CurrentSessionTransaction

router = APIRouter()


@router.post('', summary='创建额度充值订单', dependencies=[DependsTerminalAuth])
async def create_quota_recharge(
        request: Request,
        background_tasks: BackgroundTasks,
        db: CurrentSessionTransaction,
        obj: CreateQuotaRechargeParam,
) -> ResponseSchemaModel[QuotaRechargeDetail]:
    """创建微信预支付订单，到账额度由服务端的兑换配置计算。"""
    data = await recharge_service.create_recharge(db, request.user.id, obj.amount_fen)
    # function 作用域的事务依赖先提交，随后才启动后台查单。
    background_tasks.add_task(recharge_service.poll_recharge, data.recharge_no)
    return response_base.success(data=data)


@router.get('', summary='查询额度充值订单', dependencies=[DependsTerminalAuth, DependsPagination])
async def get_quota_recharges(
        request: Request,
        db: CurrentSession,
) -> ResponseSchemaModel[PageData[QuotaRechargeDetail]]:
    """分页返回登录用户的充值订单。"""
    page = await recharge_service.list_recharges(db, request.user.id)
    return response_base.success(data=page)


@router.get('/{recharge_no}', summary='查询并核对充值支付状态', dependencies=[DependsTerminalAuth])
async def get_quota_recharge(
        request: Request,
        recharge_no: str,
) -> ResponseSchemaModel[QuotaRechargeDetail]:
    """仅核对当前用户的订单，微信已支付时同时补记到账额度。"""
    data = await recharge_service.sync_recharge(recharge_no, user_id=request.user.id)
    return response_base.success(data=data)


@router.post('/notify', summary='微信充值支付回调')
async def quota_recharge_notify(
        request: Request,
        db: CurrentSessionTransaction,
) -> dict[str, str]:
    """由服务层对微信通知验签解密，事务提交成功后响应支付平台。"""
    await recharge_service.confirm_recharge(db, dict(request.headers), await request.body())
    return {'code': 'SUCCESS', 'message': '成功'}
