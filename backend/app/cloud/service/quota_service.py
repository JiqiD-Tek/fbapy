"""额度查询、设备用量和故事任务结算。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.cloud.model import Baby, Device, User, UserQuota, UserQuotaChange
from backend.app.cloud.model.m2m import user_device
from backend.app.cloud.service.device.store.event_store import event_store
from backend.app.cloud.schema.quota import DeviceUsageQuotaResult, UpdateDeviceUsageParam, UserQuotaDetail
from backend.common.exception import errors
from backend.common.pagination import paging_data
from backend.core.conf import settings


class UsageCalculator:
    """将原始用量换算为整数单位，1 元估算成本对应 100 万单位。"""

    # ASR 按 4.5 元/小时，TTS 按 0.0003 元/字符。
    ASR_UNITS_PER_SECOND = 1_250
    TTS_UNITS_PER_CHARACTER = 300
    # 只有字符数时，按输入和输出文本合计的字符数估算 LLM 用量。
    LLM_UNITS_PER_CHARACTER_ESTIMATE = 4

    @classmethod
    def calculate_quantity(cls, *, asr_seconds: int, asr_characters: int, tts_characters: int) -> int:
        if asr_seconds < 0 or asr_characters < 0 or tts_characters < 0:
            return 0

        asr_quantity = asr_seconds * cls.ASR_UNITS_PER_SECOND
        tts_quantity = tts_characters * cls.TTS_UNITS_PER_CHARACTER
        llm_quantity = (asr_characters + tts_characters) * cls.LLM_UNITS_PER_CHARACTER_ESTIMATE

        return asr_quantity + llm_quantity + tts_quantity


class QuotaService:
    @classmethod
    async def get_user_quota(cls, db: AsyncSession, user_id: int) -> UserQuotaDetail:
        account = await cls.get_or_create_user_quota(db, user_id)
        return UserQuotaDetail.model_validate(account)

    @classmethod
    async def get_device_quota(cls, db: AsyncSession, did: str) -> DeviceUsageQuotaResult:
        _, user = await cls._device_owner(db, did)
        quota = await cls.get_user_quota(db, user.id)
        return DeviceUsageQuotaResult(did=did, user=user, balance_quantity=quota.balance_quantity)

    @staticmethod
    async def list_changes(db: AsyncSession, user_id: int, *, change_types: list[str] | None) -> dict:
        stmt = select(UserQuotaChange).where(UserQuotaChange.user_id == user_id)
        if change_types:
            stmt = stmt.where(UserQuotaChange.change_type.in_(change_types))
        return await paging_data(db, stmt.order_by(UserQuotaChange.id.desc()))

    @classmethod
    async def settle_device_usage(cls, db: AsyncSession, did: str,
                                  obj: UpdateDeviceUsageParam) -> DeviceUsageQuotaResult:
        document = None
        async with db.begin():
            device = await db.scalar(select(Device).where(Device.did == did, Device.deleted == 0))
            if device is None:
                raise errors.NotFoundError(msg='设备不存在')

            account = await cls.get_or_create_user_quota(db, obj.quota_user_id)
            user = await db.get(User, account.user_id)
            metrics = obj.model_dump(include={'asr_seconds', 'asr_characters', 'tts_characters'})
            change = await cls._charge_usage(db, account, did, obj.event_type, obj.event_key, metrics)
            if obj.content is not None:
                baby = await db.scalar(select(Baby).where(Baby.device_id == device.id, Baby.deleted == 0))
                document = {
                    '_id': f'chat:{obj.event_key}',
                    'did': did,
                    'user_id': baby.user_id if baby else user.id,
                    'baby_id': baby.id if baby else None,
                    'content': obj.content.model_dump(),
                    'created_time': change.created_time,
                }
            result = DeviceUsageQuotaResult(did=did, user=user, balance_quantity=account.balance_quantity)

        # 先提交扣费。重复上报也补写聊天，MongoDB 故障不会触发再次扣费。
        if document is not None:
            try:
                await event_store.save_chat(device.model, document)
            except Exception as exc:
                raise errors.GatewayError(msg='额度已结算，聊天记录保存失败，请使用相同事件标识重试') from exc
        return result

    @classmethod
    async def story_billing_user(cls, db: AsyncSession, did: str) -> int:
        _, user = await cls._device_owner(db, did)
        account = await cls.get_or_create_user_quota(db, user.id)
        if account.balance_quantity <= 0:
            raise errors.RequestError(msg='可用额度不足')
        return user.id

    @classmethod
    async def settle_story(cls, db: AsyncSession, user_id: int, did: str, task_id: str,
                           metrics: dict[str, int]) -> None:
        account = await cls.get_or_create_user_quota(db, user_id)
        await cls._charge_usage(db, account, did, 'STORY', task_id, metrics)

    @staticmethod
    async def _charge_usage(
            db: AsyncSession, account: UserQuota, did: str, event_type: str, event_key: str,
            metrics: dict[str, int],
    ) -> UserQuotaChange:
        """调用方已锁定账户；重复事件返回原流水，保持首次结算时间。"""
        stmt = select(UserQuotaChange).where(
            UserQuotaChange.change_type == event_type, UserQuotaChange.business_key == event_key,
        ).with_for_update()
        previous = await db.scalar(stmt)
        if previous is not None:
            if previous.user_id != account.user_id or previous.did != did or previous.usage_metrics != metrics:
                raise errors.ConflictError(msg='该用量标识已用于其他消费')
            return previous
        quantity = UsageCalculator.calculate_quantity(**metrics)
        if quantity <= 0:
            raise errors.RequestError(msg='结算用量必须大于零')
        charged_quantity = min(quantity, account.balance_quantity)
        account.balance_quantity -= charged_quantity
        change = UserQuotaChange(
            user_id=account.user_id,
            change_type=event_type,
            business_key=event_key,
            did=did,
            quantity_delta=-charged_quantity,
            balance_after=account.balance_quantity,
            usage_metrics=metrics,
        )
        db.add(change)
        await db.flush()
        return change

    @staticmethod
    async def get_or_create_user_quota(db: AsyncSession, user_id: int) -> UserQuota:
        """锁定账户；首次开户时，将初始余额与赠送流水写入同一事务。"""
        # 新账户还没有可锁的行，先锁用户以串行处理并发开户。
        user = await db.scalar(select(User.id).where(User.id == user_id, User.deleted == 0).with_for_update())
        if user is None:
            raise errors.NotFoundError(msg='用户不存在')
        stmt = select(UserQuota).where(UserQuota.user_id == user_id).with_for_update()
        user_quota = await db.scalar(stmt.execution_options(populate_existing=True))
        if user_quota is not None:
            return user_quota

        initial = settings.QUOTA_INITIAL_QUANTITY
        user_quota = UserQuota(user_id=user_id, balance_quantity=initial)
        db.add(user_quota)
        if initial:
            db.add(UserQuotaChange(
                user_id=user_id, change_type='GRANT', business_key=f'welcome:{user_id}',
                quantity_delta=initial, balance_after=initial, remark='首次开户赠送额度',
            ))
        await db.flush()
        return user_quota

    @staticmethod
    async def _device_owner(db: AsyncSession, did: str) -> tuple[int, User]:
        stmt = (
            select(Device.id, User)
            .join(user_device, user_device.c.device_id == Device.id)
            .join(User, User.id == user_device.c.user_id)
            .where(Device.did == did, Device.deleted == 0, User.deleted == 0, user_device.c.is_primary.is_(True))
        )
        owner = (await db.execute(stmt)).tuples().one_or_none()
        if owner is None:
            raise errors.RequestError(msg='当前设备未设置额度主用户')
        return owner


quota_service = QuotaService()
