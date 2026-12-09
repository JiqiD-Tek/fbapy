"""额度查询、设备用量和故事任务结算。"""

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.cloud.model import Baby, Device, User, UserQuota, UserQuotaChange
from backend.app.cloud.model.m2m import user_device
from backend.app.cloud.service.device.store.event_store import event_store
from backend.app.cloud.schema.quota import DeviceUsageQuotaResult, UpdateDeviceUsageParam, UserQuotaDetail
from backend.common.exception import errors
from backend.common.log import log
from backend.common.pagination import paging_data
from backend.core.conf import settings


class UsageCalculator:
    """将原始用量换算为整数单位，1 元估算成本对应 100 万单位。"""

    # ASR：4.5 元/小时 = 0.075 元/分钟 = 0.00125 元/秒
    ASR_UNITS_PER_SECOND = 1_250

    # TTS：豆包 TTS2.0 / 声音复刻2.0 = 0.0003 元/字符
    TTS_UNITS_PER_CHARACTER = 300

    # LLM 粗估：
    # 真实按 token 计费；当前账单可见输出约 3.6 units/token。
    # 若暂时只能拿到字符数，这里用 4 units/字符 做保守整数近似。
    LLM_UNITS_PER_CHARACTER_ESTIMATE = 4

    @classmethod
    def calculate_quantity(cls, *, asr_seconds: int, asr_characters: int, tts_characters: int) -> int:
        """合计 ASR、TTS 和估算的 LLM 成本单位，负数输入返回零。"""
        if asr_seconds < 0 or asr_characters < 0 or tts_characters < 0:
            return 0

        asr_quantity = asr_seconds * cls.ASR_UNITS_PER_SECOND
        tts_quantity = tts_characters * cls.TTS_UNITS_PER_CHARACTER
        llm_quantity = (asr_characters + tts_characters) * cls.LLM_UNITS_PER_CHARACTER_ESTIMATE

        return asr_quantity + llm_quantity + tts_quantity


class QuotaService:
    """查询用户额度并结算用量，消费事件通过业务标识防止重复扣费。"""

    @classmethod
    async def get_user_quota(cls, db: AsyncSession, user_id: int) -> UserQuotaDetail:
        """查询余额，缺少账户时在调用方事务内创建并发放初始额度。"""
        user_quota = await cls.get_or_create_user_quota(db, user_id)
        return UserQuotaDetail.model_validate(user_quota)

    @staticmethod
    async def list_changes(db: AsyncSession, user_id: int, *, change_types: list[str] | None) -> dict:
        """按用户和变更类型分页查询流水，按生成顺序倒序返回。"""
        stmt = select(UserQuotaChange).where(UserQuotaChange.user_id == user_id)
        if change_types:
            stmt = stmt.where(UserQuotaChange.change_type.in_(change_types))
        return await paging_data(db, stmt.order_by(UserQuotaChange.id.desc()))

    @classmethod
    async def get_device_quota(cls, db: AsyncSession, did: str) -> DeviceUsageQuotaResult:
        """返回设备当前主用户和余额，供设备在开始使用前保存计费归属。"""
        _, user = await cls._device_owner(db, did)
        quota = await cls.get_user_quota(db, user.id)
        return DeviceUsageQuotaResult(did=did, user=user, balance_quantity=quota.balance_quantity)

    @classmethod
    async def settle_device_usage(cls, db: AsyncSession, did: str,
                                  obj: UpdateDeviceUsageParam) -> DeviceUsageQuotaResult:
        """在独立 SQL 事务中结算，再幂等补写聊天；调用方传入未开启事务的会话。"""
        document = None
        try:
            async with db.begin():
                device = await db.scalar(select(Device).where(Device.did == did, Device.deleted == 0))
                if device is None:
                    raise errors.NotFoundError(msg='设备不存在')

                user_quota = await cls.get_or_create_user_quota(db, obj.quota_user_id)
                user = await db.get(User, user_quota.user_id)
                metrics = obj.model_dump(include={'asr_seconds', 'asr_characters', 'tts_characters'})
                change = await cls._charge_usage(db, user_quota, did, obj.event_type, obj.event_key, metrics)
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
                result = DeviceUsageQuotaResult(did=did, user=user, balance_quantity=user_quota.balance_quantity)
        except SQLAlchemyError:
            log.opt(exception=True).error(
                '设备额度结算事务失败，did={}，user_id={}，event_type={}，event_key={}',
                did, obj.quota_user_id, obj.event_type, obj.event_key,
            )
            raise

        # 先提交扣费。重复上报也补写聊天，MongoDB 故障不会触发再次扣费。
        if document is not None:
            try:
                await event_store.save_chat(device.model, document)
            except Exception as exc:
                log.opt(exception=True).error(
                    '额度已提交但聊天补写失败，did={}，user_id={}，event_type={}，event_key={}，model={}',
                    did, obj.quota_user_id, obj.event_type, obj.event_key, device.model,
                )
                raise errors.GatewayError(msg='额度已结算，聊天记录保存失败，请使用相同事件标识重试') from exc
        return result

    @classmethod
    async def story_billing_user(cls, db: AsyncSession, did: str) -> int:
        """故事提交前校验余额，返回应保存在任务中的计费用户 ID。"""
        _, user = await cls._device_owner(db, did)
        user_quota = await cls.get_or_create_user_quota(db, user.id)
        if user_quota.balance_quantity <= 0:
            raise errors.RequestError(msg='可用额度不足')
        return user.id

    @classmethod
    async def settle_story(cls, db: AsyncSession, user_id: int, did: str, task_id: str,
                           metrics: dict[str, int]) -> None:
        """按任务开始时保存的用户结算故事，事务由任务调用方提交。"""
        user_quota = await cls.get_or_create_user_quota(db, user_id)
        await cls._charge_usage(db, user_quota, did, 'STORY', task_id, metrics)

    @staticmethod
    async def get_or_create_user_quota(db: AsyncSession, user_id: int) -> UserQuota:
        """在调用方事务内锁定账户，首次开户时同时写入初始余额和赠送流水。"""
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
                quantity_delta=initial, balance_after=initial,
            ))
        await db.flush()
        return user_quota

    @staticmethod
    async def _charge_usage(
            db: AsyncSession, user_quota: UserQuota, did: str, event_type: str, event_key: str,
            metrics: dict[str, int],
    ) -> UserQuotaChange:
        """在已锁定账户上扣费，同一业务标识只结算一次并返回首次流水。"""
        stmt = select(UserQuotaChange).where(
            UserQuotaChange.change_type == event_type, UserQuotaChange.business_key == event_key,
        ).with_for_update()
        previous = await db.scalar(stmt)
        if previous is not None:
            if previous.user_id != user_quota.user_id or previous.did != did:
                log.warning(
                    '消费事件重试信息不一致，did={}，user_id={}，event_type={}，event_key={}，原流水ID={}',
                    did, user_quota.user_id, event_type, event_key, previous.id,
                )
                raise errors.ConflictError(msg='该用量标识已用于其他消费')
            return previous
        quantity = UsageCalculator.calculate_quantity(**metrics)
        if quantity <= 0:
            raise errors.RequestError(msg='结算用量必须大于零')
        charged_quantity = min(quantity, user_quota.balance_quantity)
        if charged_quantity < quantity:
            log.warning(
                '已完成消费按余额封顶扣费，did={}，user_id={}，event_type={}，event_key={}，'
                '换算用量={}，实际扣费={}',
                did, user_quota.user_id, event_type, event_key, quantity, charged_quantity,
            )
        user_quota.balance_quantity -= charged_quantity
        change = UserQuotaChange(
            user_id=user_quota.user_id,
            change_type=event_type,
            business_key=event_key,
            did=did,
            quantity_delta=-charged_quantity,
            balance_after=user_quota.balance_quantity,
        )
        db.add(change)
        await db.flush()
        return change

    @staticmethod
    async def _device_owner(db: AsyncSession, did: str) -> tuple[int, User]:
        """解析设备当前主用户，仅用于新用量的额度查询和故事提交。"""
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
