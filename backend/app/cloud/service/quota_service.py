from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.cloud.model import Device, User, UserQuota, UserQuotaChange
from backend.app.cloud.model.m2m import user_device
from backend.common.exception import errors


class UsageCalculator:
    ASR_UNITS_PER_SECOND = 1_250
    TTS_UNITS_PER_CHARACTER = 300
    LLM_UNITS_PER_CHARACTER_ESTIMATE = 4

    @classmethod
    def calculate_quantity(cls, *, asr_seconds: int, asr_characters: int, tts_characters: int) -> int:
        if asr_seconds < 0 or asr_characters < 0 or tts_characters < 0:
            return 0
        return asr_seconds * cls.ASR_UNITS_PER_SECOND + tts_characters * cls.TTS_UNITS_PER_CHARACTER + (
                    asr_characters + tts_characters) * cls.LLM_UNITS_PER_CHARACTER_ESTIMATE


class QuotaService:
    @staticmethod
    async def get_primary_user(*, db: AsyncSession, did: str) -> User | None:
        stmt = (select(User).join(user_device, user_device.c.user_id == User.id).join(Device,
                                                                                      Device.id == user_device.c.device_id).where(
            Device.did == did).order_by(user_device.c.is_primary.desc(), user_device.c.created_time.asc(),
                                        User.id.asc()))
        result = await db.execute(stmt)
        return result.scalars().first()

    @classmethod
    async def get_quota(cls, *, db: AsyncSession, did: str) -> tuple[User | None, UserQuota | None]:
        user = await cls.get_primary_user(db=db, did=did)
        if user is None:
            return None, None
        result = await db.execute(select(UserQuota).where(UserQuota.user_id == user.id))
        return user, result.scalar_one_or_none()

    @classmethod
    async def build_result(cls, *, db: AsyncSession, did: str) -> dict[str, object]:
        user, quota = await cls.get_quota(db=db, did=did)
        balance = int(quota.balance_quantity) if quota is not None else None
        frozen = int(quota.frozen_quantity) if quota is not None else None
        return {'did': did, 'quota_user': user, 'balance_quantity': balance, 'frozen_quantity': frozen,
                'available_quantity': max(balance - frozen, 0) if balance is not None and frozen is not None else None}

    @classmethod
    async def ensure_quota_available(cls, *, db: AsyncSession, did: str) -> None:
        user, quota = await cls.get_quota(db=db, did=did)
        if user is None:
            raise errors.RequestError(msg='No primary quota user is configured for this device')
        if quota is None or int(quota.balance_quantity) - int(quota.frozen_quantity) <= 0:
            raise errors.RequestError(msg='Insufficient available quota')

    @classmethod
    async def record_usage(cls, *, db: AsyncSession, did: str, event_type: str, event_key: str, asr_seconds: int,
                           asr_characters: int, tts_characters: int) -> bool:
        quantity = UsageCalculator.calculate_quantity(asr_seconds=asr_seconds, asr_characters=asr_characters,
                                                      tts_characters=tts_characters)
        if quantity <= 0:
            raise errors.RequestError(msg='Usage quantity must be greater than zero')
        user = await cls.get_primary_user(db=db, did=did)
        if user is None:
            raise errors.RequestError(msg='No primary quota user is configured for this device')
        try:
            async with db.begin_nested():
                existing = await db.execute(select(UserQuotaChange.id).where(UserQuotaChange.change_type == event_type,
                                                                             UserQuotaChange.business_key == event_key))
                if existing.scalar_one_or_none() is not None:
                    return False
                result = await db.execute(select(UserQuota).where(UserQuota.user_id == user.id).with_for_update())
                quota = result.scalar_one_or_none()
                if quota is None:
                    raise errors.RequestError(msg='Quota account is not enabled for the primary user')
                available = int(quota.balance_quantity) - int(quota.frozen_quantity)
                if available < quantity:
                    raise errors.RequestError(msg='Insufficient available quota')
                quota.balance_quantity = int(quota.balance_quantity) - quantity
                db.add(UserQuotaChange(user_id=user.id, change_type=event_type, business_key=event_key,
                                       quantity_delta=-quantity, balance_after=int(quota.balance_quantity), did=did,
                                       usage_metrics={'asr_seconds': asr_seconds, 'asr_characters': asr_characters,
                                                      'tts_characters': tts_characters}, remark='Device quota usage'))
                await db.flush()
                return True
        except IntegrityError:
            existing = await db.execute(select(UserQuotaChange.id).where(UserQuotaChange.change_type == event_type,
                                                                         UserQuotaChange.business_key == event_key))
            if existing.scalar_one_or_none() is not None:
                return False
            raise


quota_service = QuotaService()
