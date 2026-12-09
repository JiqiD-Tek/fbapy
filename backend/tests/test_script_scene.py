"""剧本场景的 SQL 持久化、接口筛选及历史数据迁移。"""

import asyncio
import json
import sqlite3

from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateIndex, CreateTable

from backend.app.cloud.api.v1.resource.script import router
from backend.app.cloud.model import Script
from backend.app.cloud.schema.resource.huoshan import HuoshanToyStoryScriptResult
from backend.app.cloud.schema.resource.script import CreateScriptParam, GetScriptDetail, ScriptLine, UpdateScriptParam
from backend.app.cloud.service.resource.huoshan import service as huoshan
from backend.app.cloud.service.resource.script_service import script_service
from backend.common.security.jwt import DependsJwtAuth
from backend.database.db import get_db, get_db_transaction


@asynccontextmanager
async def script_database():
    engine = create_async_engine('sqlite+aiosqlite://')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            ddl = str(CreateTable(Script.__table__).compile(dialect=conn.dialect))
            await conn.exec_driver_sql(ddl.replace('BIGINT', 'INTEGER'))
            for index in Script.__table__.indexes:
                await conn.exec_driver_sql(str(CreateIndex(index).compile(dialect=conn.dialect)))
        yield sessions
    finally:
        await engine.dispose()


def test_scene_create_read_update_and_list_filters():
    async def run():
        async with script_database() as sessions:
            async def read_session():
                async with sessions() as db:
                    yield db

            async def write_session():
                async with sessions.begin() as db:
                    yield db

            app = FastAPI()
            app.include_router(router, prefix='/scripts')
            app.dependency_overrides[get_db] = read_session
            app.dependency_overrides[get_db_transaction] = write_session
            app.dependency_overrides[DependsJwtAuth.dependency] = lambda: 'test-token'
            base = {
                'title': '测试剧本', 'author': 'AI', 'summary': '给用户看的摘要', 'remark': '原始创作要求',
                'content': [{'toy_id': 1, 'text': '你好'}],
            }
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                created = []
                for scene in ('story', 'feihualing', None, 'story_extra'):
                    response = await client.post('/scripts', json={**base, 'scene': scene})
                    item = response.raise_for_status().json()['data']
                    assert item['scene'] == scene
                    assert item['toy_ids'] == [1]
                    assert item['summary'] == base['summary'] and item['remark'] == base['remark']
                    created.append(item)

                for scene in ('story', 'feihualing'):
                    response = await client.get('/scripts', params={'scene': scene, 'author': 'AI', 'resource_type': 0})
                    page = response.raise_for_status().json()['data']
                    assert page['total'] == 1
                    assert [row['scene'] for row in page['items']] == [scene]
                    assert page['items'][0]['toy_ids'] == [1]
                all_rows = (await client.get('/scripts')).raise_for_status().json()['data']
                assert all_rows['total'] == 4
                assert (await client.get('/scripts', params={'scene': 'unknown'})).json()['data']['total'] == 0

                pk = created[1]['id']
                (await client.put(f'/scripts/{pk}', json={'title': '只改标题'})).raise_for_status()
                assert (await client.get(f'/scripts/{pk}')).json()['data']['scene'] == 'feihualing'
                (await client.put(f'/scripts/{pk}', json={'scene': 'story'})).raise_for_status()
                assert (await client.get('/scripts', params={'scene': 'story'})).json()['data']['total'] == 2
                (await client.put(f'/scripts/{pk}', json={'scene': None})).raise_for_status()
                detail = (await client.get(f'/scripts/{pk}')).raise_for_status().json()['data']
                assert detail['scene'] is None
                assert detail['toy_ids'] == [1]
                assert detail['summary'] == base['summary'] and detail['remark'] == base['remark']

                assert (await client.post('/scripts', json={**base, 'scene': 'x' * 33})).status_code == 422
                assert (await client.put(f'/scripts/{pk}', json={'scene': ''})).status_code == 422
                assert (await client.get('/scripts', params={'scene': 'x' * 33})).status_code == 422

            async with sessions() as db:
                saved = await db.get(Script, int(pk))
                assert saved.scene is None
                assert saved.toy_ids == [1]

    asyncio.run(run())


@pytest.mark.parametrize('scene', ['story', 'feihualing'])
def test_generated_script_saves_task_scene(monkeypatch, scene):
    async def run():
        async with script_database() as sessions:
            monkeypatch.setattr(huoshan, 'async_db_session', sessions)
            result = HuoshanToyStoryScriptResult(
                task_id='generated-task', toy_ids=[2, 1, 2], scene=scene, text='请创作一段互动',
                model='test', is_completed=True, task_status=2,
            )
            service = huoshan.HuoshanVoiceService()
            monkeypatch.setattr(service, 'get_toy_story_script', AsyncMock(return_value=result))
            content = [ScriptLine(toy_id=1, text='生成的台词', start_at='00:00:00.000', end_at='00:00:02.000')]
            monkeypatch.setattr(huoshan.script_audio_builder, 'build', AsyncMock(
                return_value=(content, 'https://example.com/generated.mp3'),
            ))
            await service._save_toy_story_script(task_id=result.task_id)
            async with sessions() as db:
                saved = (await db.scalars(select(Script))).one()
                assert saved.scene == scene
                # 保留任务中的参与玩偶，即使某个玩偶最终没有台词。
                assert saved.toy_ids == [1, 2]
                assert saved.author == 'AI' and saved.duration == 2
                assert saved.summary == result.text and saved.remark == result.text

    asyncio.run(run())


def test_scene_migration_preserves_historical_records():
    sql_file = Path(__file__).resolve().parents[1] / 'scripts/sql/add_script_scene.sql'
    with sqlite3.connect(':memory:') as conn:
        conn.execute('CREATE TABLE u_script (id INTEGER PRIMARY KEY, remark VARCHAR(500))')
        conn.execute('INSERT INTO u_script (id, remark) VALUES (1, ?)', ('历史创作要求',))
        conn.executescript(sql_file.read_text(encoding='utf-8'))
        assert conn.execute('SELECT scene, remark FROM u_script WHERE id = 1').fetchone() == (None, '历史创作要求')
        assert 'idx_script_scene' in {row[1] for row in conn.execute('PRAGMA index_list(u_script)')}


def test_script_toy_ids_are_maintained_for_creation_and_content_changes():
    async def run():
        async with script_database() as sessions:
            async with sessions.begin() as db:
                obj = CreateScriptParam(
                    title='参与玩偶', toy_ids=[9, 2, 2],
                    content=[ScriptLine(toy_id=3, text='第三个玩偶'), ScriptLine(toy_id=1, text='第一个玩偶')],
                )
                script = await script_service.create_script(db=db, obj=obj)
                pk = script.id
                assert script.toy_ids == [1, 2, 3, 9]
                assert obj.toy_ids == [9, 2, 2]
                assert GetScriptDetail.model_validate(script).toy_ids == [1, 2, 3, 9]

            async with sessions.begin() as db:
                await script_service.update_script(db=db, pk=pk, obj=UpdateScriptParam(title='只改标题'))
            async with sessions() as db:
                assert (await db.get(Script, pk)).toy_ids == [1, 2, 3, 9]

            async with sessions.begin() as db:
                await script_service.update_script(db=db, pk=pk, obj=UpdateScriptParam(
                    content=[ScriptLine(toy_id=5, text='新台词'), ScriptLine(toy_id=2, text='新台词')],
                ))
            async with sessions() as db:
                assert (await db.get(Script, pk)).toy_ids == [2, 5]

            async with sessions.begin() as db:
                await script_service.update_script(db=db, pk=pk, obj=UpdateScriptParam(toy_ids=[9, 2, 9]))
            async with sessions() as db:
                assert (await db.get(Script, pk)).toy_ids == [2, 5, 9]

            async with sessions.begin() as db:
                await script_service.update_script(db=db, pk=pk, obj=UpdateScriptParam(
                    toy_ids=[11], content=[ScriptLine(toy_id=6, text='再次修改')],
                ))
            async with sessions() as db:
                assert (await db.get(Script, pk)).toy_ids == [6, 11]

    asyncio.run(run())


def test_toy_ids_migration_initializes_historical_and_future_records():
    sql_file = Path(__file__).resolve().parents[1] / 'scripts/sql/add_script_toy_ids.sql'
    with sqlite3.connect(':memory:') as conn:
        conn.execute('CREATE TABLE u_script (id INTEGER PRIMARY KEY, content JSON)')
        conn.execute('INSERT INTO u_script (id, content) VALUES (1, ?)', (json.dumps([{'toy_id': 1}]),))
        conn.executescript(sql_file.read_text(encoding='utf-8'))
        conn.execute('INSERT INTO u_script (id) VALUES (2)')
        assert [json.loads(row[0]) for row in conn.execute('SELECT toy_ids FROM u_script ORDER BY id')] == [[], []]
        assert json.loads(conn.execute('SELECT content FROM u_script WHERE id = 1').fetchone()[0]) == [{'toy_id': 1}]


@pytest.mark.parametrize('toy_ids', [None, [0], [-1]])
def test_script_toy_ids_reject_null_and_non_positive_ids(toy_ids):
    with pytest.raises(ValueError):
        CreateScriptParam(title='剧本', content=[ScriptLine(toy_id=1, text='台词')], toy_ids=toy_ids)
    with pytest.raises(ValueError):
        UpdateScriptParam(toy_ids=toy_ids)
