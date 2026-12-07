import asyncio
import json
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Text, delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.schema import CreateTable

from backend.app.cloud.api.v1.terminal import router
from backend.app.cloud.model import Baby, Device, Toy, User, UserQuota, UserQuotaChange, UserQuotaRecharge
from backend.app.cloud.model.m2m import user_device
from backend.app.cloud.schema.user import AuthLoginParam, DeviceAuthParam, GetUserInfoDetail, UserDeviceParam
from backend.app.cloud.service.auth_service import auth_service
from backend.app.cloud.service.device_service import device_service
from backend.app.cloud.service.device.store.event_store import event_store
from backend.app.cloud.service.quota_service import UsageCalculator, quota_service
from backend.app.cloud.service import recharge_service as recharge_module
from backend.common.exception import errors
from backend.common.providers.wechat_pay import wechat_pay_service_v3 as pay
from backend.common.security.auth import DependsDeviceAuth
from backend.common.security.jwt import DependsJwtAuth
from backend.core.conf import settings
from backend.database.db import get_db, get_db_transaction
from backend.database.mongo import mongo
from backend.scripts import migrate_device_chats


class MemoryCursor:
    def __init__(self, rows):
        self.rows = deepcopy(rows)

    def sort(self, fields):
        for key, direction in reversed(fields):
            self.rows.sort(key=lambda row: row[key], reverse=direction == -1)
        return self

    def skip(self, amount):
        self.rows = self.rows[amount:]
        return self

    def limit(self, amount):
        self.rows = self.rows[:amount]
        return self

    async def to_list(self):
        return deepcopy(self.rows)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.rows:
            raise StopAsyncIteration
        return self.rows.pop(0)


class MemoryCollection:
    def __init__(self):
        self.documents = {}
        self.fail_next = False

    async def update_one(self, filters, update, upsert):
        if self.fail_next:
            self.fail_next = False
            raise ConnectionError('MongoDB unavailable')
        self.documents.setdefault(filters['_id'], deepcopy(update['$setOnInsert']))

    def find(self, filters, projection=None):
        rows = []
        for document in self.documents.values():
            matches = True
            for key, value in filters.items():
                if isinstance(value, dict):
                    matches = matches and value['$gte'] <= document[key] < value['$lt']
                else:
                    matches = matches and document.get(key) == value
            if matches:
                rows.append(document)
        return MemoryCursor(rows)

    async def count_documents(self, filters):
        return len((await self.find(filters).to_list()))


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
    collection = MemoryCollection()
    def chat_collection(name):
        assert name == 'js61_chats'
        return collection

    monkeypatch.setattr(mongo, 'collection', chat_collection)
    monkeypatch.setattr(Toy.__table__.c.system_prompt, 'type', Text())
    engine = create_async_engine('sqlite+aiosqlite://')
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    tables = [User, Device, Baby, Toy, UserQuota, UserQuotaChange, UserQuotaRecharge]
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
    async def read_session():
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = read_session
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
        content = {
            'user_message': '你好',
            'replies': [
                {'toy_id': 1, 'reply_message': '嗨'},
                {'toy_id': 2, 'reply_message': '你好呀'},
            ],
        }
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
        # SQL 已提交后模拟 MongoDB 故障，重试需要补写而非再次扣费。
        collection.fail_next = True
        with pytest.raises(errors.GatewayError):
            await client.post('/quota/device/usage', json={**body, 'content': content})
        async with sessions() as db:
            assert (await db.scalar(select(UserQuota).where(UserQuota.user_id == owner.id))).balance_quantity == 692
            first_change = await db.scalar(select(UserQuotaChange).where(UserQuotaChange.business_key == 'chat-1'))
            settled_at = first_change.created_time.replace(microsecond=0)
        assert collection.documents == {}
        for _ in range(2):
            response = await client.post('/quota/device/usage', json={**body, 'content': content})
            data = response.raise_for_status().json()['data']
            assert data['balance_quantity'] == 692
            assert str(data['user']['id']) == str(owner.id)
        # 同一事件重试直接返回原结算结果；不再比对原始用量参数。
        repeated = await client.post('/quota/device/usage', json={**body, 'content': content, 'tts_characters': 2})
        assert repeated.raise_for_status().json()['data']['balance_quantity'] == 692
        with pytest.raises(errors.ConflictError):
            await client.post('/quota/device/usage', json={**body, 'content': content, 'quota_user_id': other.id})

        async with sessions.begin() as db:
            assert len(collection.documents) == 1
            chat = collection.documents['chat:chat-1']
            assert chat['user_id'] == other.id and chat['content'] == content
            assert chat['created_time'] == settled_at
            assert set(chat) == {'_id', 'did', 'user_id', 'baby_id', 'content', 'created_time'}
            assert await db.scalar(select(func.count()).select_from(UserQuotaChange).where(UserQuotaChange.user_id == owner.id)) == 1
        chat_page = (await client.get(f'/device/{device.id}/chat')).raise_for_status().json()['data']
        assert chat_page['total'] == 1 and chat_page['items'][0]['did'] == 'D'
        assert chat_page['items'][0]['id'] == 'chat:chat-1'
        assert chat_page['items'][0]['created_time'] == settled_at.strftime('%Y-%m-%d %H:%M:%S')
        assert len(chat_page['items'][0]['content']['replies']) == 2
        report_rows = await event_store.query_chats(
            baby_id=chat['baby_id'], start_time=settled_at - timedelta(seconds=1),
            end_time=settled_at + timedelta(seconds=1),
        )
        assert report_rows == [(settled_at, content)]
        assert await event_store.query_chats(
            baby_id=chat['baby_id'], start_time=settled_at - timedelta(seconds=1), end_time=settled_at,
        ) == []
        next_quota = (await client.get('/quota/device')).raise_for_status().json()['data']
        assert str(next_quota['user']['id']) == str(other.id)
        assert next_quota['balance_quantity'] == 250
        monkeypatch.setattr(settings, 'QUOTA_UNITS_PER_FEN', 5)
        monkeypatch.setattr(pay, 'pay', AsyncMock(return_value={'prepay_id': 'test-prepay'}))
        monkeypatch.setattr(pay, 'sign_prepay_id', lambda _: {'paySign': 'mock'})
        monkeypatch.setattr(recharge_module, 'async_db_session', sessions)

        async def start_after_commit(recharge_no):
            async with sessions() as db:
                assert await db.scalar(select(UserQuotaRecharge.id).where(
                    UserQuotaRecharge.recharge_no == recharge_no,
                )) is not None

        poll_recharge = AsyncMock(side_effect=start_after_commit)
        monkeypatch.setattr(recharge_module.recharge_service, 'poll_recharge', poll_recharge)
        recharge = (await client.post('/recharge', json={'amount_fen': 20})).raise_for_status().json()['data']
        poll_recharge.assert_awaited_once_with(recharge['recharge_no'])
        assert pay.pay.await_args.kwargs['total_amount'] == Decimal('0.20')
        assert recharge['credit_quantity'] == 100
        receipt = dict(out_trade_no=recharge['recharge_no'], trade_state='SUCCESS', transaction_id='wx-123',
                       appid=pay.appid, mchid=pay.mch_id, amount={'total': 21, 'currency': 'CNY'})
        monkeypatch.setattr(pay, 'callback', lambda *args: {'event_type': 'TRANSACTION.SUCCESS', 'resource': receipt})
        assert (await client.post('/recharge/notify')).status_code == 400
        receipt['amount'] = []
        assert (await client.post('/recharge/notify')).status_code == 400
        receipt['amount'] = {'total': 20, 'currency': 'CNY'}
        receipt['amount']['total'] = 20
        for _ in range(2):
            assert (await client.post('/recharge/notify')).status_code == 200
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 792
        for path, total in [('/quota/usage', 1), ('/quota/changes', 2), ('/recharge', 1)]:
            page = (await client.get(path)).raise_for_status().json()['data']
            assert page['total'] == total
            if path != '/recharge':
                assert all('usage_metrics' not in item and 'remark' not in item for item in page['items'])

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

        # 回调缺失时由主动查单补入账，后续重复回调仍只计一次。
        missed = (await client.post('/recharge', json={'amount_fen': 20})).raise_for_status().json()['data']
        receipt.update(out_trade_no=missed['recharge_no'], transaction_id='wx-missed', amount={'total': 21, 'currency': 'CNY'})
        query = AsyncMock(side_effect=lambda _: dict(receipt))
        monkeypatch.setattr(pay, 'query', query)
        current_user = owner
        with pytest.raises(errors.NotFoundError):
            await client.get(f"/recharge/{missed['recharge_no']}")
        query.assert_not_awaited()
        current_user = other
        assert (await client.get(f"/recharge/{missed['recharge_no']}")).status_code == 400
        receipt['amount']['total'] = 20
        checked = (await client.get(f"/recharge/{missed['recharge_no']}")).raise_for_status().json()['data']
        assert checked['status'] == UserQuotaRecharge.STATUS_PAID
        for _ in range(2):
            (await client.post('/recharge/notify')).raise_for_status()
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 450

        # 查询期间回调已入账，较旧的 NOTPAY 查询结果不能覆盖已支付状态。
        racing = (await client.post('/recharge', json={'amount_fen': 20})).raise_for_status().json()['data']
        receipt.update(out_trade_no=racing['recharge_no'], transaction_id='wx-racing')

        async def callback_during_query(recharge_no):
            async with sessions.begin() as db:
                await recharge_module.recharge_service.confirm_recharge(db, {}, b'')
            return {
                'out_trade_no': recharge_no, 'trade_state': 'NOTPAY',
                'appid': pay.appid, 'mchid': pay.mch_id,
            }

        monkeypatch.setattr(pay, 'query', AsyncMock(side_effect=callback_during_query))
        checked = await recharge_module.recharge_service.sync_recharge(racing['recharge_no'])
        assert checked.status == UserQuotaRecharge.STATUS_PAID
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 550

        closed = (await client.post('/recharge', json={'amount_fen': 20})).raise_for_status().json()['data']
        monkeypatch.setattr(pay, 'query', AsyncMock(return_value={
            'out_trade_no': closed['recharge_no'], 'trade_state': 'CLOSED',
            'appid': 'other-app', 'mchid': pay.mch_id,
        }))
        with pytest.raises(errors.GatewayError):
            await recharge_module.recharge_service.sync_recharge(closed['recharge_no'])
        async with sessions() as db:
            assert await db.scalar(select(UserQuotaRecharge.status).where(
                UserQuotaRecharge.recharge_no == closed['recharge_no'],
            )) == UserQuotaRecharge.STATUS_PENDING

        monkeypatch.setattr(pay, 'query', AsyncMock(return_value={
            'out_trade_no': closed['recharge_no'], 'trade_state': 'CLOSED',
            'appid': pay.appid, 'mchid': pay.mch_id,
        }))
        checked = await recharge_module.recharge_service.sync_recharge(closed['recharge_no'])
        assert checked.status == UserQuotaRecharge.STATUS_CLOSED
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 550

        # 会话可能在另一事务入账前就加载了 PENDING，锁定时必须刷新旧对象。
        receipt.update(out_trade_no=racing['recharge_no'], transaction_id='wx-racing')
        async with sessions.begin() as db:
            stale_order = await db.scalar(select(UserQuotaRecharge).where(
                UserQuotaRecharge.recharge_no == racing['recharge_no'],
            ))
            set_committed_value(stale_order, 'status', UserQuotaRecharge.STATUS_PENDING)
            set_committed_value(stale_order, 'transaction_id', None)
            await recharge_module.recharge_service.confirm_recharge(db, {}, b'')
            assert stale_order.status == UserQuotaRecharge.STATUS_PAID
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 550

        # 入账写入失败要保留原数据库异常，并回滚余额、流水和订单状态。
        invalid = (await client.post('/recharge', json={'amount_fen': 20})).raise_for_status().json()['data']
        receipt.update(out_trade_no=invalid['recharge_no'], transaction_id='wx-racing')
        with pytest.raises(IntegrityError):
            await client.post('/recharge/notify')
        async with sessions() as db:
            assert await db.scalar(select(UserQuotaRecharge.status).where(
                UserQuotaRecharge.recharge_no == invalid['recharge_no'],
            )) == UserQuotaRecharge.STATUS_PENDING
        assert (await client.get('/quota/me')).json()['data']['balance_quantity'] == 550

        # 实际用量超出余额时扣至零，并保存实际扣款和聊天内容。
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
            assert all(record.balance_after == 0 for record in usage_records)
            assert len(collection.documents) == 3
            account = await db.scalar(select(UserQuota).where(UserQuota.user_id == limited_user.id))
            account.balance_quantity = 50
        # 零扣费事件已记账，充值后重试也不能再次扣款或重复保存聊天。
        response = await client.post('/quota/device/usage', json={**limited_body, 'event_key': 'empty-chat'})
        assert response.raise_for_status().json()['data']['balance_quantity'] == 50
        repeated = await client.post('/quota/device/usage', json={
            **limited_body, 'event_key': 'empty-chat', 'tts_characters': 2,
        })
        assert repeated.raise_for_status().json()['data']['balance_quantity'] == 50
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
            assert len(collection.documents) == 3

    # 旧表导入保留内容和时间，重复执行不产生第二份文档。
    async with sessions.begin() as db:
        await db.execute(text("""
            CREATE TABLE u_device_chat (
                id INTEGER PRIMARY KEY, device_id INTEGER, user_id INTEGER, baby_id INTEGER,
                content TEXT, created_time DATETIME, deleted INTEGER DEFAULT 0
            )
        """))
        await db.execute(text("""
            INSERT INTO u_device_chat (id, device_id, user_id, baby_id, content, created_time, deleted)
            VALUES (:id, :device_id, :user_id, :baby_id, :content, :created_time, :deleted)
        """), [
            {'id': record_id, 'device_id': device.id, 'user_id': other.id, 'baby_id': chat['baby_id'],
             'content': json.dumps(content),
             'created_time': settled_at.replace(tzinfo=None, microsecond=371000), 'deleted': deleted}
            for record_id, deleted in [(1, 0), (2, 2)]
        ])
    monkeypatch.setattr(migrate_device_chats, 'async_db_session', sessions)
    monkeypatch.setattr(migrate_device_chats, 'dispose_database', AsyncMock())
    monkeypatch.setattr(mongo, 'init', AsyncMock())
    monkeypatch.setattr(mongo, 'aclose', AsyncMock())
    monkeypatch.setattr(type(mongo), 'ready', property(lambda self: True))
    for _ in range(2):
        await migrate_device_chats.migrate()
    assert len(collection.documents) == 4
    assert collection.documents['legacy:1']['content'] == content
    assert collection.documents['legacy:1']['created_time'] == settled_at
    assert 'legacy:2' not in collection.documents

    await engine.dispose()
