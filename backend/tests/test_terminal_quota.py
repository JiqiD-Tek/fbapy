import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateTable

from backend.app.cloud.api.v1.terminal import router
from backend.app.cloud.model import Baby, Device, DeviceChat, User, UserQuota, UserQuotaChange, UserQuotaRecharge
from backend.app.cloud.model.m2m import user_device
from backend.app.cloud.schema.user import AuthLoginParam, DeviceAuthParam, GetUserInfoDetail, UserDeviceParam
from backend.app.cloud.service.auth_service import auth_service
from backend.app.cloud.service.device_service import device_service
from backend.app.cloud.service.quota_service import UsageCalculator, quota_service
from backend.common.exception import errors
from backend.common.providers.wechat_pay import wechat_pay_service_v3 as pay
from backend.common.security.auth import DependsDeviceAuth
from backend.common.security.jwt import DependsJwtAuth
from backend.core.conf import settings
from backend.database.db import get_db, get_db_transaction


@pytest.mark.parametrize(('seconds', 'inputs', 'outputs', 'quantity'), [
    (0, 0, 0, 0), (1, 0, 0, 1250), (0, 10, 0, 40), (0, 0, 1, 304), (-1, 10, 1, 0),
])
def test_usage_calculator(seconds, inputs, outputs, quantity):
    assert UsageCalculator.calculate_quantity(
        asr_seconds=seconds, asr_characters=inputs, tts_characters=outputs,
    ) == quantity


def test_device_settlement_and_payment(monkeypatch):
    asyncio.run(exercise_quota(monkeypatch))


async def exercise_quota(monkeypatch):
    monkeypatch.setattr(settings, 'QUOTA_INITIAL_QUANTITY', 250)
    engine = create_async_engine('sqlite+aiosqlite://')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    tables = [User, Device, Baby, DeviceChat, UserQuota, UserQuotaChange, UserQuotaRecharge]
    async with engine.begin() as conn:
        for table in [*(model.__table__ for model in tables), user_device]:
            ddl = str(CreateTable(table).compile(dialect=conn.dialect))
            # SQLite 只有 INTEGER PRIMARY KEY 支持自增。
            await conn.exec_driver_sql(ddl.replace('BIGINT', 'INTEGER'))

    async with sessions.begin() as db:
        owner = User(nickname='主用户', openid='test-openid')
        other = User(nickname='共享用户')
        device = Device(did='D', mac='mac', sn='sn', model='js61')
        db.add_all([owner, other, device])
        await db.flush()
        for user in [owner, other]:
            await device_service.bind_device(db=db, obj=UserDeviceParam(user_id=user.id, device_id=device.id))
        db.add(UserQuota(user_id=owner.id, balance_quantity=1000))
        db.add(Baby(name='小雨', device_id=device.id, user_id=other.id))

    async with sessions.begin() as db:
        signup = AuthLoginParam(email='signup@example.org')
        new_user = await auth_service._register_user(db, signup)
        await auth_service._register_user(db, signup)
        grant = (await db.scalars(select(UserQuotaChange).where(UserQuotaChange.user_id == new_user.id))).one()
        assert (grant.change_type, grant.quantity_delta, grant.balance_after) == ('GRANT', 250, 250)

    async def session():
        async with sessions.begin() as db:
            yield db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_db_transaction] = session
    app.dependency_overrides[DependsDeviceAuth.dependency] = lambda: DeviceAuthParam.model_validate(
        {'did': 'D', 'mac': 'mac', 'sn': 'sn', 'model': 'js61'}
    )
    current_user = owner

    def login(request: Request):
        request.scope['user'] = GetUserInfoDetail.model_validate(current_user)
    app.dependency_overrides[DependsJwtAuth.dependency] = login

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/quota/device')
        data = response.raise_for_status().json()['data']
        assert response.headers['cache-control'] == 'no-store'
        assert set(data) == {'did', 'user', 'balance_quantity'}
        assert data['balance_quantity'] == 1000
        assert str(data['user']['id']) == str(owner.id)
        content = {'user_message': '你好', 'replies': [{'toy_id': 1, 'reply_message': '嗨'}]}
        body = dict(quota_user_id=owner.id, event_type='CHAT', event_key='chat-1', asr_seconds=0, asr_characters=1, tts_characters=1)
        assert (await client.post('/quota/device/usage', json=body)).status_code == 422
        assert (await client.post('/quota/device/usage', json={
            **body, 'content': content, 'asr_seconds': -1,
        })).status_code == 422
        # 使用已开始，但首次结算前已换主用户并解除原用户的绑定。
        async with sessions.begin() as db:
            story_user_id = await quota_service.story_billing_user(db, 'D')
            await device_service.bind_device(db=db, obj=UserDeviceParam(
                user_id=other.id, device_id=device.id, is_primary=True,
            ))
            await db.execute(delete(user_device).where(
                user_device.c.device_id == device.id, user_device.c.user_id == owner.id,
            ))
        for _ in range(2):
            response = await client.post('/quota/device/usage', json={**body, 'content': content})
            data = response.raise_for_status().json()['data']
            assert data['balance_quantity'] == 692
            assert str(data['user']['id']) == str(owner.id)
        with pytest.raises(errors.ConflictError):
            await client.post('/quota/device/usage', json={**body, 'content': content, 'tts_characters': 2})

        async with sessions.begin() as db:
            assert await db.scalar(select(func.count()).select_from(DeviceChat)) == 1
            chat = await db.scalar(select(DeviceChat))
            assert chat.user_id == other.id and chat.content == content
            assert await db.scalar(select(func.count()).select_from(UserQuotaChange).where(UserQuotaChange.user_id == owner.id)) == 1
        next_quota = (await client.get('/quota/device')).raise_for_status().json()['data']
        assert str(next_quota['user']['id']) == str(other.id)
        assert next_quota['balance_quantity'] == 250
        monkeypatch.setattr(settings, 'QUOTA_UNITS_PER_FEN', 5)
        monkeypatch.setattr(pay, 'pay', AsyncMock(return_value={'prepay_id': 'test-prepay'}))
        monkeypatch.setattr(pay, 'sign_prepay_id', lambda _: {'paySign': 'mock'})
        recharge = (await client.post('/recharge', json={'amount_fen': 20})).raise_for_status().json()['data']
        assert pay.pay.await_args.kwargs['total_amount'] == Decimal('0.20')
        assert recharge['credit_quantity'] == 100
        receipt = dict(out_trade_no=recharge['recharge_no'], trade_state='SUCCESS', transaction_id='wx-123',
                       appid=pay.appid, mchid=pay.mch_id, amount={'total': 21, 'currency': 'CNY'})
        monkeypatch.setattr(pay, 'callback', lambda *args: {'event_type': 'TRANSACTION.SUCCESS', 'resource': receipt})
        assert (await client.post('/recharge/notify')).status_code == 400
        receipt['amount']['total'] = 20
        for _ in range(2):
            assert (await client.post('/recharge/notify')).status_code == 200
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 792
        for path, total in [('/quota/usage', 1), ('/quota/changes', 2), ('/recharge', 1)]:
            assert (await client.get(path)).raise_for_status().json()['data']['total'] == total

        # 故事开始时确定付款人，完成时设备已经换绑。
        metrics = {'asr_seconds': 0, 'asr_characters': 1, 'tts_characters': 1}
        for _ in range(2):
            async with sessions.begin() as db:
                await quota_service.settle_story(db, story_user_id, 'D', 'story-1', metrics)
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 484

        # 第二个用户已在首次设备查询时开户，充值前再次读取余额。
        current_user = other
        async with sessions.begin() as db:
            (await db.get(User, other.id)).openid = 'second-openid'
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 250
        first_order = (await client.post('/recharge', json={'amount_fen': 20})).raise_for_status().json()['data']
        receipt.update(out_trade_no=first_order['recharge_no'], transaction_id='wx-second')
        for _ in range(2):
            (await client.post('/recharge/notify')).raise_for_status()
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 350
        changes = (await client.get('/quota/changes')).json()['data']['items']
        assert [(change['change_type'], change['quantity_delta']) for change in changes] == [('RECHARGE', 100), ('GRANT', 250)]

        # 实际用量超出余额时扣至零，仍保存完整用量和聊天内容。
        async with sessions.begin() as db:
            limited_user = User(nickname='额度不足用户')
            db.add(limited_user)
            await db.flush()
            db.add(UserQuota(user_id=limited_user.id, balance_quantity=100))
        limited_body = {**body, 'quota_user_id': limited_user.id, 'content': content}
        for event_key in ['capped-chat', 'empty-chat']:
            for _ in range(2):
                response = await client.post('/quota/device/usage', json={**limited_body, 'event_key': event_key})
                assert response.raise_for_status().json()['data']['balance_quantity'] == 0
        async with sessions.begin() as db:
            usage_records = (await db.scalars(
                select(UserQuotaChange).where(UserQuotaChange.user_id == limited_user.id).order_by(UserQuotaChange.id)
            )).all()
            assert [record.quantity_delta for record in usage_records] == [-100, 0]
            assert all(record.usage_metrics == metrics and record.balance_after == 0 for record in usage_records)
            assert await db.scalar(select(func.count()).select_from(DeviceChat)) == 3
            account = await db.scalar(select(UserQuota).where(UserQuota.user_id == limited_user.id))
            account.balance_quantity = 50
        # 零扣费事件已记账，充值后重试也不能再次扣款或重复保存聊天。
        response = await client.post('/quota/device/usage', json={**limited_body, 'event_key': 'empty-chat'})
        assert response.raise_for_status().json()['data']['balance_quantity'] == 50
        with pytest.raises(errors.ConflictError):
            await client.post('/quota/device/usage', json={
                **limited_body, 'event_key': 'empty-chat', 'tts_characters': 2,
            })
        # 故事也使用同样的余额封顶结算，并在零余额时保留事件幂等记录。
        for event_key in ['capped-story', 'empty-story']:
            for _ in range(2):
                async with sessions.begin() as db:
                    await quota_service.settle_story(db, limited_user.id, 'D', event_key, metrics)
        async with sessions.begin() as db:
            story_records = (await db.scalars(select(UserQuotaChange).where(
                UserQuotaChange.user_id == limited_user.id, UserQuotaChange.change_type == 'STORY',
            ).order_by(UserQuotaChange.id))).all()
            assert [record.quantity_delta for record in story_records] == [-50, 0]
            assert await db.scalar(select(func.count()).select_from(DeviceChat)) == 3

    await engine.dispose()
