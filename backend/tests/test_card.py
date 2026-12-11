"""Card API persistence, validation, filtering and transaction rollback."""

from __future__ import annotations

import asyncio

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncSession

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateIndex, CreateTable

from backend.app.cloud.api.v1.terminal.card import router
from backend.app.cloud.api.v1.terminal.toy import router as toy_router
from backend.app.cloud.model import Card, CardSeries, Toy, ToySeries
from backend.common.exception.errors import BaseExceptionError
from backend.common.security.auth import DependsDeviceOrJwtAuth
from backend.common.security.jwt import DependsJwtAuth
from backend.database.db import get_db, get_db_transaction

CARD_NDEF = bytes.fromhex('0314d40e036a697169642e636f6d3a63617264010002fe')
CARD_NDEF_OTHER = bytes.fromhex('0314d40e036a697169642e636f6d3a636172640101fefe')
TOY_NDEF = bytes.fromhex('0313d40d036a697169642e636f6d3a746f79010002fe')
TOY_NDEF_OTHER = bytes.fromhex('0313d40d036a697169642e636f6d3a746f790101fefe')


def test_card_router_registration_and_auth_dependencies() -> None:
    from backend.app.cloud.api.router import v1
    from backend.core.conf import settings

    app = FastAPI()
    app.include_router(v1)
    document = app.openapi()
    paths = document['paths']
    assert set(document['components']['schemas']['NdefInfo']['properties']) == {
        'type_name',
        'protocol_version',
        'product_id',
    }
    prefix = f'{settings.FASTAPI_API_V1_PATH}/terminal/cards'
    assert set(paths[prefix]) == {'get', 'post'}
    assert set(paths[f'{prefix}/series']) == {'get', 'post'}
    assert set(paths[f'{prefix}/series/{{pk}}']) == {'get', 'put', 'delete'}
    assert set(paths[f'{prefix}/{{pk}}']) == {'get', 'put', 'delete'}
    assert set(paths[f'{prefix}/batch']) == {'get'}
    for route in router.routes:
        auth = (
            DependsDeviceOrJwtAuth if route.path in ('/batch', '/{pk}') and 'GET' in route.methods else DependsJwtAuth
        )
        assert auth.dependency in [dependency.call for dependency in route.dependant.dependencies]


@asynccontextmanager
async def card_client(
    *, toy: bool = False
) -> AsyncGenerator[tuple[AsyncClient, async_sessionmaker[AsyncSession]], None]:
    engine = create_async_engine('sqlite+aiosqlite://')

    @event.listens_for(engine.sync_engine, 'connect')
    def enable_foreign_keys(connection: Any, _record: Any) -> None:
        connection.execute('PRAGMA foreign_keys=ON')

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            for model in (ToySeries, Toy) if toy else (CardSeries, Card):
                # SQLite needs INTEGER PRIMARY KEY for autoincrement.
                compiler = conn.dialect.type_compiler_instance
                with patch.object(compiler, 'visit_LONGTEXT', compiler.visit_TEXT, create=True):
                    ddl = str(CreateTable(model.__table__).compile(dialect=conn.dialect))
                await conn.exec_driver_sql(ddl.replace('BIGINT', 'INTEGER').replace('LONGTEXT', 'TEXT'))
                # Existing Toy index names collide across tables in SQLite; MySQL scopes them per table.
                for index in () if toy else model.__table__.indexes:
                    await conn.exec_driver_sql(str(CreateIndex(index).compile(dialect=conn.dialect)))

        async def read_session() -> AsyncIterator[AsyncSession]:
            async with sessions() as db:
                yield db

        async def write_session() -> AsyncIterator[AsyncSession]:
            async with sessions.begin() as db:
                yield db

        app = FastAPI()
        app.include_router(toy_router if toy else router, prefix='/toys' if toy else '/cards')
        app.dependency_overrides[get_db] = read_session
        app.dependency_overrides[get_db_transaction] = write_session
        app.dependency_overrides[DependsJwtAuth.dependency] = lambda: 'test-user'
        app.dependency_overrides[DependsDeviceOrJwtAuth.dependency] = lambda: 'test-device'

        @app.exception_handler(BaseExceptionError)
        def handle_error(_request: Request, exc: BaseExceptionError) -> JSONResponse:
            return JSONResponse(status_code=int(exc.code), content={'code': int(exc.code), 'msg': exc.msg})

        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            yield client, sessions
    finally:
        await engine.dispose()


def test_card_and_series_lifecycle() -> None:
    async def run() -> None:
        async with card_client() as (client, _sessions):
            series = await client.post('/cards/series', json={'name': ' Series ', 'description': ' info '})
            series = series.raise_for_status().json()['data']
            sid = series['id']
            assert series['name'] == 'Series' and series['description'] == 'info'
            (await client.put(f'/cards/series/{sid}', json={'name': 'New series'})).raise_for_status()
            assert (await client.get(f'/cards/series/{sid}')).json()['data']['name'] == 'New series'

            payload = {
                'name': ' Card ',
                'series_id': sid,
                'ndef_bytes': CARD_NDEF.hex(),
                'color': '#ffffff',
                'tag': 'tag',
                'avatar_url': 'https://example.com/card.png',
                'summary': 'summary',
                'opening_audio_urls': [' https://example.com/open.mp3 '],
                'remark': 'remark',
            }
            card = (await client.post('/cards', json=payload)).raise_for_status().json()['data']
            pk = card['id']
            assert card['name'] == 'Card' and card['ndef_bytes'] == CARD_NDEF.hex(' ').upper()
            assert card['opening_audio_urls'] == ['https://example.com/open.mp3']
            detail = (await client.get(f'/cards/{pk}')).raise_for_status().json()['data']
            assert detail['series']['id'] == sid
            assert detail['avatar_url'] == payload['avatar_url']

            assert (await client.delete(f'/cards/series/{sid}')).status_code == 409
            (await client.put(f'/cards/{pk}', json={'name': 'Updated'})).raise_for_status()
            detail = (await client.get(f'/cards/{pk}')).json()['data']
            assert detail['series_id'] == sid and detail['summary'] == 'summary'
            (
                await client.put(
                    f'/cards/{pk}',
                    json={
                        'series_id': None,
                        'ndef_bytes': None,
                        'opening_audio_urls': [],
                        'summary': None,
                    },
                )
            ).raise_for_status()
            detail = (await client.get(f'/cards/{pk}')).json()['data']
            assert detail['series'] is None and detail['ndef_bytes'] is None
            assert detail['opening_audio_urls'] == [] and detail['summary'] is None
            (await client.delete(f'/cards/series/{sid}')).raise_for_status()
            assert (await client.get(f'/cards/series/{sid}')).status_code == 404
            (await client.delete(f'/cards/{pk}')).raise_for_status()
            assert (await client.get(f'/cards/{pk}')).status_code == 404
            assert (await client.delete(f'/cards/{pk}')).status_code == 404
            assert (await client.get('/cards')).json()['data']['total'] == 0

    asyncio.run(run())


@pytest.mark.parametrize('toy', [False, True])
def test_legacy_ndef_mirrors_read_filter_and_resave_without_padding(*, toy: bool) -> None:
    async def run() -> None:
        async with card_client(toy=toy) as (client, sessions):
            path, model, tlv = ('/toys', Toy, TOY_NDEF) if toy else ('/cards', Card, CARD_NDEF)
            payload = {'name': 'Legacy'}
            if toy:
                payload['system_prompt'] = 'Test prompt'
            pk = (await client.post(path, json=payload)).raise_for_status().json()['data']['id']
            async with sessions.begin() as db:
                await db.execute(update(model).where(model.id == int(pk)).values(ndef_bytes=tlv.ljust(128, b'\x00')))
            detail = (await client.get(f'{path}/{pk}')).raise_for_status().json()['data']
            assert detail['ndef_bytes'] == tlv.hex(' ').upper()
            assert detail['ndef_info']['product_id'] == 2
            for query in (tlv, tlv.ljust(128, b'\x00')):
                page = await client.get(path, params={'ndef_bytes': query.hex()})
                assert page.raise_for_status().json()['data']['total'] == 1
                assert page.json()['data']['items'][0]['ndef_bytes'] == tlv.hex(' ').upper()
            (await client.put(f'{path}/{pk}', json={'ndef_bytes': detail['ndef_bytes']})).raise_for_status()
            async with sessions() as db:
                assert (await db.get(model, int(pk))).ndef_bytes == tlv

    asyncio.run(run())


def test_card_ndef_duplicates_and_missing_series() -> None:
    async def run() -> None:
        async with card_client() as (client, sessions):
            payload = {'name': 'one', 'ndef_bytes': CARD_NDEF.hex()}
            first = (await client.post('/cards', json=payload)).raise_for_status().json()['data']
            second = (await client.post('/cards', json=payload)).raise_for_status().json()['data']
            pk = second['id']
            assert first['ndef_bytes'] == second['ndef_bytes'] == CARD_NDEF.hex(' ').upper()
            assert (await client.post('/cards', json={'name': 'bad', 'series_id': 999})).status_code == 404
            assert (await client.put(f'/cards/{pk}', json={'series_id': 999})).status_code == 404
            assert (await client.put(f'/cards/{pk}', json={})).status_code == 400
            (await client.put(f'/cards/{pk}', json={'ndef_bytes': CARD_NDEF_OTHER.hex()})).raise_for_status()
            async with sessions() as db:
                saved = await db.get(Card, int(pk))
                assert saved.ndef_bytes == CARD_NDEF_OTHER
            assert (await client.get('/cards')).json()['data']['total'] == 2
            assert (await client.put('/cards/999', json={'name': 'missing'})).status_code == 404
            assert (await client.delete('/cards/series/999')).status_code == 404

    asyncio.run(run())


def test_card_filters_sorting_pagination_batch_and_deleted_rows() -> None:
    async def run() -> None:
        async with card_client() as (client, sessions):
            series = (await client.post('/cards/series', json={'name': 'enabled', 'sort': 2})).json()['data']
            sid = series['id']
            (await client.post('/cards/series', json={'name': 'disabled', 'status': 0, 'sort': 1})).raise_for_status()
            series_page = await client.get('/cards/series', params={'name': ' enabled ', 'status': 1})
            assert series_page.json()['data']['total'] == 1
            assert (await client.get('/cards/series')).json()['data']['items'][0]['status'] == 0

            cards = [
                (await client.post('/cards', json=values)).json()['data']
                for values in (
                    {'name': 'Alpha one', 'series_id': sid, 'ndef_bytes': CARD_NDEF.hex(), 'sort': 10},
                    {'name': 'Alpha two', 'series_id': sid, 'status': 0, 'sort': 0},
                    {'name': 'Beta', 'sort': 1},
                    {'name': 'Hidden'},
                )
            ]
            a, b, c, hidden = [card['id'] for card in cards]
            async with sessions.begin() as db:
                await db.execute(update(Card).where(Card.id == int(hidden)).values(deleted=int(hidden)))

            page = (await client.get('/cards', params={'size': 2})).json()['data']
            assert page['total'] == 3 and [row['id'] for row in page['items']] == [b, c]
            assert (await client.get('/cards', params={'page': 2, 'size': 2})).json()['data']['items'][0]['id'] == a
            filtered = (
                await client.get(
                    '/cards',
                    params={
                        'series_id': sid,
                        'name': ' Alpha ',
                        'ndef_bytes': CARD_NDEF.hex().upper(),
                        'status': 1,
                    },
                )
            ).json()['data']
            assert filtered['total'] == 1 and filtered['items'][0]['id'] == a
            batch = await client.get('/cards/batch', params=[('card_ids', c), ('card_ids', a), ('card_ids', c)])
            assert [row['id'] for row in batch.raise_for_status().json()['data']] == [c, a]
            for invalid in (b, hidden, 999):
                assert (await client.get('/cards/batch', params={'card_ids': invalid})).status_code == 404
            assert (await client.get(f'/cards/{hidden}')).status_code == 404
            assert (await client.put(f'/cards/{hidden}', json={'name': 'restore'})).status_code == 404

    asyncio.run(run())


def test_card_request_validation() -> None:
    async def run() -> None:
        async with card_client() as (client, _sessions):
            card = (await client.post('/cards', json={'name': 'valid'})).json()['data']
            series = (await client.post('/cards/series', json={'name': 'valid'})).json()['data']
            for path, maximum in (('/cards', 128), ('/cards/series', 64)):
                for payload in ({}, {'name': '   '}, {'name': 'x' * (maximum + 1)}, {'name': 'x', 'status': 2}):
                    assert (await client.post(path, json=payload)).status_code == 422
            for path, pk in (('/cards', card['id']), ('/cards/series', series['id'])):
                for payload in ({'name': None}, {'name': ' '}, {'status': None}, {'sort': None}, {'status': 2}):
                    assert (await client.put(f'{path}/{pk}', json=payload)).status_code == 422
                assert (await client.put(f'{path}/{pk}', json={})).status_code == 400
                assert (await client.get(path, params={'status': 2})).status_code == 422
            for payload in (
                {'series_id': 0},
                {'ndef_bytes': 'ff' * 127},
                {'opening_audio_urls': [' ']},
                {'opening_audio_urls': ['x' * 513]},
            ):
                assert (await client.put(f'/cards/{card["id"]}', json=payload)).status_code == 422
            for params in ({}, {'card_ids': 0}, {'card_ids': -1}, {'card_ids': list(range(1, 102))}):
                assert (await client.get('/cards/batch', params=params)).status_code == 422
            assert (await client.get('/cards/0')).status_code == 422

    asyncio.run(run())


@pytest.mark.parametrize('toy', [False, True])
@pytest.mark.parametrize('padding', [False, True])
def test_ndef_binary_round_trip_filter_update_and_clear(*, toy: bool, padding: bool) -> None:
    async def run() -> None:
        async with card_client(toy=toy) as (client, sessions):
            path = '/toys' if toy else '/cards'
            model = Toy if toy else Card
            # Include bytes invalid in UTF-8 and trailing zero padding.
            raw = TOY_NDEF if toy else CARD_NDEF
            other = TOY_NDEF_OTHER if toy else CARD_NDEF_OTHER
            expected_info = {
                'type_name': 'jiqid.com:toy' if toy else 'jiqid.com:card',
                'protocol_version': 1,
                'product_id': 2,
            }
            submitted = raw.ljust(128, b'\x00') if padding else raw
            payload = {'name': 'NDEF', 'ndef_bytes': submitted.hex(' ').upper() if padding else submitted.hex()}
            if toy:
                payload['system_prompt'] = 'Test prompt'
            created = (await client.post(path, json=payload)).raise_for_status().json()['data']
            pk = created['id']
            assert created['ndef_bytes'] == raw.hex(' ').upper()
            assert created['ndef_info'] == expected_info
            assert 'tag_id' not in created
            async with sessions() as db:
                saved = await db.get(model, int(pk))
                assert isinstance(saved.ndef_bytes, bytes) and saved.ndef_bytes == raw
            detail = (await client.get(f'{path}/{pk}')).raise_for_status().json()['data']
            assert detail['ndef_bytes'] == raw.hex(' ').upper()
            assert detail['ndef_info'] == expected_info
            batch = await client.get(f'{path}/batch', params={'toy_ids' if toy else 'card_ids': pk})
            assert batch.raise_for_status().json()['data'][0]['ndef_bytes'] == raw.hex(' ').upper()
            assert batch.json()['data'][0]['ndef_info'] == expected_info
            page = await client.get(path, params={'ndef_bytes': created['ndef_bytes']})
            assert page.raise_for_status().json()['data']['total'] == 1
            assert page.json()['data']['items'][0]['ndef_info'] == expected_info
            page = await client.get(path, params={'ndef_bytes': other.hex()})
            assert page.raise_for_status().json()['data']['total'] == 0
            (await client.put(f'{path}/{pk}', json={'name': 'Renamed'})).raise_for_status()
            assert (await client.get(f'{path}/{pk}')).json()['data']['ndef_bytes'] == raw.hex(' ').upper()
            (await client.put(f'{path}/{pk}', json={'ndef_bytes': other.hex()})).raise_for_status()
            updated = (await client.get(f'{path}/{pk}')).json()['data']
            assert updated['ndef_bytes'] == other.hex(' ').upper()
            assert updated['ndef_info'] == expected_info | {'product_id': 510}
            for invalid in ('', '0', raw.hex()[:-1], '00' * 127, 'ff' * 129, 'gg' * 128, '00 ' * 128):
                response = await client.put(f'{path}/{pk}', json={'ndef_bytes': invalid})
                assert response.status_code == 422
                assert (await client.get(path, params={'ndef_bytes': invalid})).status_code == 422
                assert (await client.post(path, json=payload | {'ndef_bytes': invalid})).status_code == 422
            assert (await client.put(f'{path}/{pk}', json={'ndef_bytes': [0] * 128})).status_code == 422
            message_end = 2 + raw[1]
            malformed = ['ff' * 128, (CARD_NDEF if toy else TOY_NDEF).hex()]
            # Protocol headers, lengths, domain, ASCII, version, reserved ID, FE and padding.
            for offset, value in (
                (0, 0x04),
                (1, raw[1] + 1),
                (2, 0xD0),
                (4, 0x04),
                (5, ord('x')),
                (5, 0xFF),
                (message_end - 3, 2),
                (message_end - 1, 0),
                (message_end, 0),
                (message_end + 1, 1),
            ):
                corrupted = bytearray(raw.ljust(128, b'\x00'))
                corrupted[offset] = value
                malformed.append(corrupted.hex())
            for invalid in malformed:
                response = await client.put(f'{path}/{pk}', json={'ndef_bytes': invalid})
                assert response.status_code == 422
                assert response.json()['detail'][0]['loc'] == ['body', 'ndef_bytes']
                assert (await client.post(path, json=payload | {'ndef_bytes': invalid})).status_code == 422
                assert (await client.get(path, params={'ndef_bytes': invalid})).status_code == 422
            async with sessions() as db:
                assert (await db.get(model, int(pk))).ndef_bytes == other
            (await client.put(f'{path}/{pk}', json={'ndef_bytes': None})).raise_for_status()
            cleared = (await client.get(f'{path}/{pk}')).json()['data']
            assert cleared['ndef_bytes'] is None and cleared['ndef_info'] is None
            async with sessions() as db:
                assert (await db.get(model, int(pk))).ndef_bytes is None

    asyncio.run(run())
