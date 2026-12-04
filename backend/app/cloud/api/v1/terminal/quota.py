from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from backend.app.cloud.model import UserQuota, UserQuotaChange, UserQuotaRecharge
from backend.app.cloud.schema.quota import (
    CreateQuotaRechargeParam,
    DeviceUsageQuotaResult,
    QuotaChangeDetail,
    QuotaRechargeDetail,
    UpdateDeviceUsageParam,
    UserQuotaDetail,
)
from backend.app.cloud.schema.user import DeviceAuthParam
from backend.app.cloud.service.quota_service import quota_service
from backend.common.pagination import DependsPagination, PageData, paging_data
from backend.common.response.response_schema import ResponseSchemaModel, response_base
from backend.common.security.auth import DependsDeviceAuth
from backend.common.security.jwt import DependsJwtAuth
from backend.database.db import CurrentSession, CurrentSessionTransaction
from backend.common.providers.wechat_pay import wechat_pay_service_v3
from backend.utils.timezone import timezone

router = APIRouter()


# 设备端
@router.get('/device', summary='查询设备额度', dependencies=[DependsDeviceAuth])
async def get_device_quota(
        db: CurrentSession,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseSchemaModel[DeviceUsageQuotaResult]:
    data = await quota_service.build_result(db=db, did=auth_ctx.did)
    return response_base.success(data=DeviceUsageQuotaResult.model_validate(data))


@router.post('/device/usage', summary='更新设备额度使用记录', dependencies=[DependsDeviceAuth])
async def update_device_quota(
        db: CurrentSessionTransaction,
        obj: UpdateDeviceUsageParam,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseSchemaModel[DeviceUsageQuotaResult]:
    await quota_service.record_usage(
        db=db,
        did=auth_ctx.did,
        event_type=obj.event_type,
        event_key=obj.event_key,
        asr_seconds=obj.asr_seconds,
        asr_characters=obj.asr_characters,
        tts_characters=obj.tts_characters,
    )
    data = await quota_service.build_result(db=db, did=auth_ctx.did)
    return response_base.success(data=DeviceUsageQuotaResult.model_validate(data))


# 小程序端
@router.get('/me', summary='查询当前用户额度', dependencies=[DependsJwtAuth])
async def get_my_quota(
        request: Request,
        db: CurrentSession,
) -> ResponseSchemaModel[UserQuotaDetail]:
    result = await db.execute(select(UserQuota).where(UserQuota.user_id == request.user.id))
    quota = result.scalar_one_or_none()
    data = {
        'user_id': request.user.id,
        'balance_quantity': int(quota.balance_quantity) if quota else 0,
        'frozen_quantity': int(quota.frozen_quantity) if quota else 0,
        'available_quantity': (
            max(int(quota.balance_quantity) - int(quota.frozen_quantity), 0) if quota else 0
        ),
    }
    return response_base.success(data=UserQuotaDetail.model_validate(data))


@router.post('/recharges', summary='创建额度充值订单', dependencies=[DependsJwtAuth])
async def create_quota_recharge(
        request: Request,
        db: CurrentSessionTransaction,
        obj: CreateQuotaRechargeParam,
) -> ResponseSchemaModel[QuotaRechargeDetail]:
    user = request.user
    if not user.openid:
        from backend.common.exception import errors
        raise errors.RequestError(msg='当前用户未绑定微信 openid')

    recharge = UserQuotaRecharge(
        user_id=user.id,
        recharge_no=uuid.uuid4().hex,
        description=obj.description,
        amount_fen=obj.amount_fen,
        credit_quantity=obj.credit_quantity,
    )
    db.add(recharge)
    await db.flush()
    payment = await wechat_pay_service_v3.pay(
        openid=user.openid,
        out_trade_no=recharge.recharge_no,
        total_amount=obj.amount_fen,
        desc=obj.description,
    )
    recharge.prepay_id = str(payment.get('prepay_id') or '') or None
    await db.flush()
    data = QuotaRechargeDetail.model_validate(recharge).model_dump()
    if recharge.prepay_id:
        data['pay_params'] = wechat_pay_service_v3.sign_prepay_id(recharge.prepay_id)
    return response_base.success(data=QuotaRechargeDetail.model_validate(data))


@router.get('/recharges', summary='查询额度充值订单', dependencies=[DependsJwtAuth, DependsPagination])
async def get_quota_recharges(
        request: Request,
        db: CurrentSession,
) -> ResponseSchemaModel[PageData[QuotaRechargeDetail]]:
    stmt = select(UserQuotaRecharge).where(UserQuotaRecharge.user_id == request.user.id).order_by(
        UserQuotaRecharge.id.desc()
    )
    page = await paging_data(db, stmt)
    page['items'] = [QuotaRechargeDetail.model_validate(item) for item in page['items']]
    return response_base.success(data=page)


@router.post('/recharges/notify', summary='微信充值支付回调')
async def quota_recharge_notify(
        request: Request,
        db: CurrentSessionTransaction,
) -> dict[str, str]:
    headers = {key: value for key, value in request.headers.items()}
    payload = wechat_pay_service_v3.callback(headers, await request.body())
    recharge_no = str(payload.get('out_trade_no') or '').strip()
    if not recharge_no:
        return {'code': 'FAIL', 'message': 'missing out_trade_no'}

    result = await db.execute(
        select(UserQuotaRecharge).where(UserQuotaRecharge.recharge_no == recharge_no).with_for_update()
    )
    recharge = result.scalar_one_or_none()
    if recharge is None:
        return {'code': 'FAIL', 'message': 'recharge not found'}
    if recharge.status == UserQuotaRecharge.STATUS_PAID:
        return {'code': 'SUCCESS', 'message': '成功'}
    if str(payload.get('trade_state') or '') != 'SUCCESS':
        return {'code': 'SUCCESS', 'message': 'ignored'}

    amount = ((payload.get('amount') or {}).get('total'))
    if amount is not None and int(amount) != int(recharge.amount_fen):
        return {'code': 'FAIL', 'message': 'amount mismatch'}

    quota_result = await db.execute(select(UserQuota).where(UserQuota.user_id == recharge.user_id).with_for_update())
    quota = quota_result.scalar_one_or_none()
    if quota is None:
        quota = UserQuota(user_id=recharge.user_id, balance_quantity=0, frozen_quantity=0)
        db.add(quota)
        await db.flush()
    quota.balance_quantity = int(quota.balance_quantity) + int(recharge.credit_quantity)
    db.add(UserQuotaChange(
        user_id=recharge.user_id,
        change_type='RECHARGE',
        business_key=recharge.recharge_no,
        quantity_delta=int(recharge.credit_quantity),
        balance_after=int(quota.balance_quantity),
        remark='Quota recharge',
    ))
    recharge.status = UserQuotaRecharge.STATUS_PAID
    recharge.transaction_id = str(payload.get('transaction_id') or '').strip() or None
    recharge.paid_time = timezone.now()
    return {'code': 'SUCCESS', 'message': '成功'}


@router.get('/changes', summary='查询额度使用流水', dependencies=[DependsJwtAuth, DependsPagination])
async def get_quota_changes(
        request: Request,
        db: CurrentSession,
        change_type: str | None = Query(None, max_length=16),
) -> ResponseSchemaModel[PageData[QuotaChangeDetail]]:
    stmt = select(UserQuotaChange).where(UserQuotaChange.user_id == request.user.id)
    if change_type:
        stmt = stmt.where(UserQuotaChange.change_type == change_type)
    stmt = stmt.order_by(UserQuotaChange.id.desc())
    page = await paging_data(db, stmt)
    page['items'] = [QuotaChangeDetail.model_validate(item) for item in page['items']]
    return response_base.success(data=page)
