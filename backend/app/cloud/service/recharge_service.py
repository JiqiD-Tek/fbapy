"""微信额度充值订单及支付入账。"""

import asyncio
import uuid
from asyncio import to_thread
from decimal import Decimal
from time import monotonic
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.cloud.model import User, UserQuotaChange, UserQuotaRecharge
from backend.app.cloud.schema.recharge import QuotaRechargeDetail
from backend.app.cloud.service.quota_service import quota_service
from backend.common.exception import errors
from backend.common.log import log
from backend.common.pagination import paging_data
from backend.common.providers.wechat_pay import wechat_pay_service_v3
from backend.core.conf import settings
from backend.database.db import async_db_session
from backend.utils.timezone import timezone


class RechargeService:
    """管理充值订单；回调使用调用方事务，主动核对和轮询自行管理会话。"""

    POLL_INTERVAL_SECONDS = 10
    POLL_TIMEOUT_SECONDS = wechat_pay_service_v3.TIME_OUT + 60

    @staticmethod
    async def create_recharge(db: AsyncSession, user_id: int, amount_fen: int) -> QuotaRechargeDetail:
        """保存订单及兑换量快照，调用微信预支付并返回小程序支付参数。"""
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
        try:
            payment = await wechat_pay_service_v3.pay(
                openid=user.openid,
                out_trade_no=recharge.recharge_no,
                total_amount=Decimal(amount_fen) / 100,
                desc=recharge.description,
            )
        except Exception:
            log.opt(exception=True).error(
                '创建微信预支付失败，recharge_no={}，user_id={}，amount_fen={}',
                recharge.recharge_no, user_id, amount_fen,
            )
            raise
        prepay_id = payment.get('prepay_id')
        if not prepay_id:
            log.error('微信预支付缺少 prepay_id，recharge_no={}，user_id={}', recharge.recharge_no, user_id)
            raise errors.GatewayError(msg='微信支付未返回预支付单号')
        recharge.prepay_id = prepay_id
        order = QuotaRechargeDetail.model_validate(recharge)
        order.pay_params = wechat_pay_service_v3.sign_prepay_id(recharge.prepay_id)
        return order

    @staticmethod
    async def list_recharges(db: AsyncSession, user_id: int) -> dict:
        """分页查询指定用户的充值订单，按创建顺序倒序返回。"""
        stmt = select(UserQuotaRecharge).where(UserQuotaRecharge.user_id == user_id)
        return await paging_data(db, stmt.order_by(UserQuotaRecharge.id.desc()))

    @classmethod
    async def sync_recharge(cls, recharge_no: str, *, user_id: int | None = None) -> QuotaRechargeDetail:
        """主动查询微信支付状态；网络请求期间不持有数据库事务或行锁。"""
        async with async_db_session() as db:
            stmt = select(UserQuotaRecharge).where(UserQuotaRecharge.recharge_no == recharge_no)
            if user_id is not None:
                stmt = stmt.where(UserQuotaRecharge.user_id == user_id)
            recharge = await db.scalar(stmt)
            if recharge is None:
                raise errors.NotFoundError(msg='充值订单不存在')
            if recharge.status != UserQuotaRecharge.STATUS_PENDING:
                return QuotaRechargeDetail.model_validate(recharge)

        payment = await wechat_pay_service_v3.query(recharge_no)
        if (
            payment.get('out_trade_no') != recharge_no
            or payment.get('appid') != wechat_pay_service_v3.appid
            or payment.get('mchid') != wechat_pay_service_v3.mch_id
        ):
            log.warning('微信查单返回的订单归属不匹配，recharge_no={}', recharge_no)
            raise errors.GatewayError(msg='微信查单返回的订单信息不匹配')

        async with async_db_session.begin() as db:
            if payment.get('trade_state') == 'SUCCESS':
                recharge = await cls._apply_payment(db, payment)
            else:
                recharge = await db.scalar(select(UserQuotaRecharge).where(
                    UserQuotaRecharge.recharge_no == recharge_no,
                ).with_for_update())
                if recharge is None:
                    raise errors.NotFoundError(msg='充值订单不存在')
                # 查询期间回调可能已入账，只更新仍在等待支付的订单。
                terminal_status = {
                    'CLOSED': UserQuotaRecharge.STATUS_CLOSED,
                    'REVOKED': UserQuotaRecharge.STATUS_CLOSED,
                    'PAYERROR': UserQuotaRecharge.STATUS_FAILED,
                }.get(payment.get('trade_state'))
                if recharge.status == UserQuotaRecharge.STATUS_PENDING and terminal_status is not None:
                    recharge.status = terminal_status
            return QuotaRechargeDetail.model_validate(recharge)

    @classmethod
    async def confirm_recharge(cls, db: AsyncSession, headers: dict[str, str], body: bytes) -> None:
        """验签并锁定订单，首次支付成功时将余额、流水和订单状态写入同一事务。"""
        payload = await cls._verified_payment(headers, body)
        if payload is None:
            return
        await cls._apply_payment(db, payload)

    @classmethod
    async def poll_recharge(cls, recharge_no: str) -> None:
        """有限时间内补偿支付回调，暂时查单失败时继续重试，超时保留待支付状态。"""
        deadline = monotonic() + cls.POLL_TIMEOUT_SECONDS
        while monotonic() < deadline:
            try:
                recharge = await cls.sync_recharge(recharge_no)
                if recharge.status != UserQuotaRecharge.STATUS_PENDING:
                    return
            except errors.NotFoundError:
                log.warning('充值查单任务结束，订单不存在，recharge_no={}', recharge_no)
                return
            except Exception:
                log.opt(exception=True).warning('充值主动查单失败，将重试，recharge_no={}', recharge_no)
            await asyncio.sleep(cls.POLL_INTERVAL_SECONDS)
        log.warning('充值查单已超时，保留订单状态等待回调或主动核对，recharge_no={}', recharge_no)

    @staticmethod
    async def _verified_payment(headers: dict[str, str], body: bytes) -> dict[str, Any] | None:
        """通过 SDK 验签解密并读取成功通知，商户和金额由入账方法核对。"""
        try:
            notification = await to_thread(wechat_pay_service_v3.callback, headers, body)
        except Exception:
            log.opt(exception=True).warning('微信支付通知验签或解密异常')
            raise
        if not isinstance(notification, dict):
            log.warning('微信支付通知验签失败')
            raise errors.HTTPError(code=401, msg='微信通知验签失败')
        if notification.get('event_type') != 'TRANSACTION.SUCCESS':
            return None
        payload = notification.get('resource')
        if not isinstance(payload, dict):
            log.warning('微信支付成功通知缺少交易信息，notification_id={}', notification.get('id'))
            raise errors.HTTPError(code=400, msg='微信支付通知缺少交易信息')
        return payload

    @classmethod
    async def _apply_payment(cls, db: AsyncSession, payload: dict[str, Any]) -> UserQuotaRecharge:
        """回调和主动查单共用入账逻辑；锁定订单后检查状态，避免重复加额度。"""
        if (
                payload.get('appid') != wechat_pay_service_v3.appid
                or payload.get('mchid') != wechat_pay_service_v3.mch_id
                or payload.get('trade_state') != 'SUCCESS'
                or not payload.get('transaction_id')
        ):
            log.warning(
                '微信支付通知交易信息不匹配，recharge_no={}，trade_state={}',
                payload.get('out_trade_no'), payload.get('trade_state'),
            )
            raise errors.HTTPError(code=400, msg='微信支付信息不匹配')
        recharge_no = str(payload.get('out_trade_no') or '').strip()
        if not recharge_no:
            log.warning('微信支付通知缺少商户订单号')
            raise errors.HTTPError(code=400, msg='缺少商户订单号')
        recharge = await db.scalar(
            select(UserQuotaRecharge)
            .where(UserQuotaRecharge.recharge_no == recharge_no)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if recharge is None:
            log.warning('微信支付通知的充值订单不存在，recharge_no={}', recharge_no)
            raise errors.HTTPError(code=404, msg='充值订单不存在')
        amount = payload.get('amount')
        if not isinstance(amount, dict):
            raise errors.HTTPError(code=400, msg='微信支付信息缺少订单金额')
        if amount.get('total') != recharge.amount_fen or amount.get('currency') != 'CNY':
            log.warning(
                '微信充值金额或币种不匹配，recharge_no={}，订单金额={}，通知金额={}，通知币种={}',
                recharge_no, recharge.amount_fen, amount.get('total'), amount.get('currency'),
            )
            raise errors.HTTPError(code=400, msg='订单金额或币种不匹配')
        if recharge.status == UserQuotaRecharge.STATUS_PAID:
            log.debug('忽略已入账的重复支付通知，recharge_no={}', recharge_no)
            return recharge
        if recharge.status != UserQuotaRecharge.STATUS_PENDING:
            log.warning('充值订单状态无法入账，recharge_no={}，status={}', recharge_no, recharge.status)
            raise errors.HTTPError(code=409, msg='订单状态无法入账')

        user_id = recharge.user_id
        try:
            await cls._credit_recharge(db, recharge)
            recharge.status = UserQuotaRecharge.STATUS_PAID
            recharge.transaction_id = str(payload.get('transaction_id') or '').strip() or None
            recharge.paid_time = timezone.now()
            await db.flush()
        except SQLAlchemyError:
            log.opt(exception=True).error(
                '充值入账写入失败，recharge_no={}，user_id={}', recharge_no, user_id,
            )
            raise
        return recharge

    @staticmethod
    async def _credit_recharge(db: AsyncSession, recharge: UserQuotaRecharge) -> None:
        """锁定用户额度并追加充值流水，调用方负责提交事务及保证订单幂等。"""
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
