"""微信额度充值订单及支付入账。"""

import uuid
from asyncio import to_thread
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.cloud.model import User, UserQuotaChange, UserQuotaRecharge
from backend.app.cloud.schema.recharge import QuotaRechargeDetail
from backend.app.cloud.service.quota_service import quota_service
from backend.common.exception import errors
from backend.common.pagination import paging_data
from backend.common.providers.wechat_pay import wechat_pay_service_v3
from backend.core.conf import settings
from backend.utils.timezone import timezone


class RechargeService:
    @staticmethod
    async def create_recharge(db: AsyncSession, user_id: int, amount_fen: int) -> QuotaRechargeDetail:
        user = await db.get(User, user_id)
        if user is None or not user.openid:
            raise errors.RequestError(msg='当前用户未绑定微信 openid')
        if not settings.QUOTA_UNITS_PER_FEN:
            raise errors.ServerError(msg='尚未配置充值兑换比例')

        recharge = UserQuotaRecharge(
            user_id=user.id,
            recharge_no=uuid.uuid4().hex,
            description='用户额度充值',
            amount_fen=amount_fen,
            credit_quantity=amount_fen * settings.QUOTA_UNITS_PER_FEN,
        )
        db.add(recharge)
        await db.flush()
        payment = await wechat_pay_service_v3.pay(
            openid=user.openid,
            out_trade_no=recharge.recharge_no,
            total_amount=Decimal(amount_fen) / 100,
            desc=recharge.description,
        )
        prepay_id = payment.get('prepay_id')
        if not prepay_id:
            raise errors.GatewayError(msg='微信支付未返回预支付单号')
        recharge.prepay_id = prepay_id
        order = QuotaRechargeDetail.model_validate(recharge)
        order.pay_params = wechat_pay_service_v3.sign_prepay_id(recharge.prepay_id)
        return order

    @classmethod
    async def confirm_recharge(cls, db: AsyncSession, headers: dict[str, str], body: bytes) -> None:
        payload = await cls._verified_payment(headers, body)
        if payload is None:
            return

        recharge_no = str(payload.get('out_trade_no') or '').strip()
        if not recharge_no:
            raise errors.HTTPError(code=400, msg='缺少商户订单号')
        recharge = await db.scalar(
            select(UserQuotaRecharge).where(UserQuotaRecharge.recharge_no == recharge_no).with_for_update()
        )
        if recharge is None:
            raise errors.HTTPError(code=404, msg='充值订单不存在')
        amount = payload.get('amount') or {}
        if amount.get('total') != recharge.amount_fen or amount.get('currency') != 'CNY':
            raise errors.HTTPError(code=400, msg='订单金额或币种不匹配')
        if recharge.status == UserQuotaRecharge.STATUS_PAID:
            return
        if recharge.status != UserQuotaRecharge.STATUS_PENDING:
            raise errors.HTTPError(code=409, msg='订单状态无法入账')

        await cls._credit_recharge(db, recharge)
        recharge.status = UserQuotaRecharge.STATUS_PAID
        recharge.transaction_id = str(payload.get('transaction_id') or '').strip() or None
        recharge.paid_time = timezone.now()

    @staticmethod
    async def list_recharges(db: AsyncSession, user_id: int) -> dict:
        stmt = select(UserQuotaRecharge).where(UserQuotaRecharge.user_id == user_id)
        return await paging_data(db, stmt.order_by(UserQuotaRecharge.id.desc()))

    @staticmethod
    async def _verified_payment(headers: dict[str, str], body: bytes) -> dict[str, Any] | None:
        notification = await to_thread(wechat_pay_service_v3.callback, headers, body)
        if not isinstance(notification, dict):
            raise errors.HTTPError(code=401, msg='微信通知验签失败')
        if notification.get('event_type') != 'TRANSACTION.SUCCESS':
            return None
        payload = notification.get('resource')
        if not isinstance(payload, dict):
            raise errors.HTTPError(code=400, msg='微信支付通知缺少交易信息')
        if (
                payload.get('appid') != wechat_pay_service_v3.appid
                or payload.get('mchid') != wechat_pay_service_v3.mch_id
                or payload.get('trade_state') != 'SUCCESS'
                or not payload.get('transaction_id')
        ):
            raise errors.HTTPError(code=400, msg='微信支付信息不匹配')
        return payload

    @staticmethod
    async def _credit_recharge(db: AsyncSession, recharge: UserQuotaRecharge) -> None:
        quota = await quota_service.get_or_create_user_quota(db, recharge.user_id)
        quota.balance_quantity += recharge.credit_quantity
        db.add(UserQuotaChange(
            user_id=recharge.user_id,
            change_type='RECHARGE',
            business_key=recharge.recharge_no,
            quantity_delta=recharge.credit_quantity,
            balance_after=quota.balance_quantity,
            remark='额度充值',
        ))


recharge_service = RechargeService()
