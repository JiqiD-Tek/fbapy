"""短按随机剧本的匹配规则、可播放状态和路由验证。"""

import asyncio
import json

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateTable

from backend.app.cloud.api.v1.resource.script import router
from backend.app.cloud.crud.resource.crud_script import script_dao
from backend.app.cloud.model import Script
from backend.app.cloud.schema.user import DeviceAuthParam, GetUserInfoDetail
from backend.app.cloud.service.resource.script_service import script_service
from backend.common.enums import DataBaseType
from backend.common.security.auth import DependsDeviceOrJwtAuth
from backend.core.conf import settings
from backend.database.db import get_db


@asynccontextmanager
async def random_script_database():
    engine = create_async_engine('sqlite+aiosqlite://')

    @event.listens_for(engine.sync_engine, 'connect')
    def register_functions(connection, _record):
        # 在 SQLite 中执行生产 MySQL 查询，保持 JSON 集合包含和长度的语义。
        connection.create_function(
            'JSON_CONTAINS', 2, lambda document, values: int(set(json.loads(values)) <= set(json.loads(document))),
        )
        connection.create_function('JSON_LENGTH', 1, lambda document: len(json.loads(document)))
        connection.create_function('rand', 0, lambda: 0.5)

    try:
        async with engine.begin() as conn:
            ddl = str(CreateTable(Script.__table__).compile(dialect=conn.dialect))
            await conn.exec_driver_sql(ddl.replace('BIGINT', 'INTEGER'))
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def make_script(**changes):
    deleted = changes.pop('deleted', 0)
    values = dict(
        album_id=None, baby_id=None, title='可播放剧本', content_types=[1], summary=None,
        cover_url=None, author='AI', content=[{'toy_id': 1, 'text': '你好'}],
        toy_ids=[1, 2], scene='story', status=1, play_url='https://example.com/story.mp3',
    )
    script = Script(**(values | changes))
    script.deleted = deleted
    return script


@pytest.mark.parametrize('changes', [
    {'scene': 'feihualing'}, {'scene': None}, {'toy_ids': [1]}, {'toy_ids': [1, 2, 3]},
    {'deleted': 1}, {'status': 0, 'author': '编辑'}, {'status': 2}, {'resource_type': 1},
    {'play_url': None}, {'play_url': ''}, {'play_url': '   '},
])
def test_random_script_excludes_ineligible_resources(monkeypatch, changes):
    monkeypatch.setattr(settings, 'DATABASE_TYPE', DataBaseType.mysql)

    async def run():
        async with random_script_database() as sessions:
            async with sessions.begin() as db:
                db.add(make_script(**changes))
            async with sessions() as db:
                assert await script_service.get_random_script(db=db, scene='story', toy_ids=[1, 2]) is None

    asyncio.run(run())


@pytest.mark.parametrize('auth_ctx', [
    DeviceAuthParam(mac='mac', did='unbound-device', sn='sn', model='JS61'),
    GetUserInfoDetail(id=100, uuid='terminal-user'),
    object(),
])
def test_random_route_matches_toy_set_and_validates_parameters(monkeypatch, auth_ctx):
    monkeypatch.setattr(settings, 'DATABASE_TYPE', DataBaseType.mysql)

    async def run():
        async with random_script_database() as sessions:
            async with sessions.begin() as db:
                script = make_script(toy_ids=[2, 1])
                db.add(script)
                await db.flush()
                script_id = script.id

            async def read_session():
                async with sessions() as db:
                    yield db

            app = FastAPI()
            app.include_router(router, prefix='/scripts')
            app.dependency_overrides[get_db] = read_session
            app.dependency_overrides[DependsDeviceOrJwtAuth.dependency] = lambda: auth_ctx
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                response = await client.get('/scripts/random', params=[
                    ('scene', 'story'), ('toy_ids', 2), ('toy_ids', 1), ('toy_ids', 2),
                ])
                data = response.raise_for_status().json()['data']
                assert int(data['id']) == script_id
                assert data['play_url'] == 'https://example.com/story.mp3'
                assert data['content'] == [{'toy_id': 1, 'text': '你好', 'start_at': None, 'end_at': None}]
                assert data['toy_ids'] == [2, 1] and data['scene'] == 'story'
                empty = await client.get('/scripts/random', params={'scene': 'feihualing', 'toy_ids': [1, 2]})
                assert empty.raise_for_status().json()['data'] is None
                for params in (
                    {}, {'scene': 'story'}, {'toy_ids': [1, 2]},
                    {'scene': '', 'toy_ids': [1]}, {'scene': 'x' * 33, 'toy_ids': [1]},
                    {'scene': 'story', 'toy_ids': [0]}, {'scene': 'story', 'toy_ids': [-1]},
                    {'scene': 'story', 'toy_ids': ['invalid']},
                ):
                    assert (await client.get('/scripts/random', params=params)).status_code == 422

    asyncio.run(run())


@pytest.mark.parametrize('baby_id', [None, 999])
@pytest.mark.parametrize(('status', 'author'), [(0, 'AI'), (1, 'AI'), (1, '编辑')])
def test_random_script_does_not_filter_baby_ownership(monkeypatch, baby_id, status, author):
    monkeypatch.setattr(settings, 'DATABASE_TYPE', DataBaseType.mysql)

    async def run():
        async with random_script_database() as sessions:
            async with sessions.begin() as db:
                db.add(make_script(baby_id=baby_id, status=status, author=author))
            async with sessions() as db:
                result = await script_service.get_random_script(
                    db=db, scene='story', toy_ids=[2, 1],
                )
                assert result is not None
                assert result.baby_id == baby_id
                assert result.status == status

    asyncio.run(run())


@pytest.mark.parametrize(('database_type', 'dialect', 'expected'), [
    (DataBaseType.mysql, mysql.dialect(), ('JSON_CONTAINS', 'JSON_LENGTH', 'ORDER BY rand()')),
    (DataBaseType.postgresql, postgresql.dialect(), ('@>', 'jsonb_array_length', 'ORDER BY random()')),
])
def test_random_query_uses_database_random_order_and_limit(monkeypatch, database_type, dialect, expected):
    monkeypatch.setattr(settings, 'DATABASE_TYPE', database_type)
    db = AsyncMock()
    asyncio.run(script_dao.get_random(db, scene='story', toy_ids=[1, 2]))
    statement = db.scalar.call_args.args[0]
    sql = str(statement.compile(dialect=dialect))
    assert all(fragment in sql for fragment in expected)
    assert statement._limit_clause.value == 1
