"""MongoDB 文档时间规范和事件查询的回归检查。"""

import asyncio

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.cloud.schema.usage import MongoEventDetail
from backend.app.cloud.service.device.store.event_store import event_store
from backend.app.cloud.service.device.topic import parse_mqtt_topic
from backend.app.cloud.service.resource.report_service import ReportService
from backend.common.mqtt import MQTTMessageContext
from backend.database.mongo import mongo
from backend.scripts import migrate_mongo_documents
from backend.utils.timezone import timezone


def test_event_time_and_report_share_created_time():
    local_time = datetime(2026, 12, 8, 16, 30, 15, 371000, tzinfo=timezone.tz_info)
    message = MQTTMessageContext('js61/DEVICE_001/up/event', b'{}', 1, False, local_time.timestamp())
    route = parse_mqtt_topic(message.topic)
    document = event_store._build_event_document(message, route, {'service': 'active'}, 1)

    assert document['created_time'] == local_time.replace(microsecond=0)
    assert 'ts' not in document
    detail = MongoEventDetail.model_validate(document)
    assert detail.model_dump()['created_time'] == '2026-12-08 16:30:15'
    assert detail.model_dump(mode='json')['created_time'] == '2026-12-08 16:30:15'
    utc_detail = MongoEventDetail.model_validate({**document, 'created_time': local_time.astimezone(UTC)})
    assert utc_detail.model_dump()['created_time'] == '2026-12-08 16:30:15'

    start = local_time.date()
    stats = ReportService._aggregate_daily_usage([document], start, start + timedelta(days=1))
    assert stats[start]['active_count'] == 1


@pytest.mark.parametrize('service', [None, 123, {}, [], True])
def test_invalid_service_does_not_drop_event(service):
    message = MQTTMessageContext('js61/DEVICE_001/up/event', b'{}', 1, False, 123)
    document = event_store._build_event_document(
        message, parse_mqtt_topic(message.topic), {'service': service, 'payload': {'value': 0}}, 1,
    )
    assert document['service'] == ''
    assert document['payload'] == '{"value":0}'


def test_event_query_uses_local_time_and_excludes_end_boundary(monkeypatch):
    async def run():
        start = datetime(2026, 12, 8, tzinfo=timezone.tz_info)
        end = start + timedelta(days=1)
        rows = [
            {'created_time': start, 'service': 'active'},
            {'created_time': end - timedelta(seconds=1), 'service': 'active'},
            {'created_time': end, 'service': 'active'},
        ]
        collection = MagicMock()
        cursor = MagicMock()
        cursor.sort.return_value = cursor
        cursor.limit.return_value = cursor

        def find(filters, projection):
            assert set(filters) == {'baby_id', 'created_time', 'service'}
            assert filters['baby_id'] == 1 and filters['service'] == 'active'
            assert projection['created_time'] == 1 and projection['_id'] == 0
            assert not {'ts', 'model', 'category', 'event_id'} & projection.keys()
            bounds = filters['created_time']
            assert bounds == {'$gte': start, '$lt': end}
            cursor.to_list = AsyncMock(return_value=[
                row for row in rows if bounds['$gte'] <= row['created_time'] < bounds['$lt']
            ])
            return cursor

        collection.find.side_effect = find
        monkeypatch.setattr(mongo, 'collection', lambda name: collection)
        monkeypatch.setattr(type(mongo), 'ready', property(lambda self: True))
        result = await event_store.query_events(
            model='js61', baby_id=1, start_time='2026-12-08 00:00:00',
            end_time=end.astimezone(UTC).isoformat(), service=' active ', limit=10,
        )
        assert result == rows[:2]
        cursor.limit.assert_called_once_with(10)
        cursor.limit.reset_mock()
        assert await event_store.query_events(
            model='js61', baby_id=1, start_time=start, end_time=end, service='active', limit=None,
        ) == rows[:2]
        cursor.limit.assert_not_called()
        with pytest.raises(ValueError):
            await event_store.query_events(model='js61', baby_id=1, limit=0)
        with pytest.raises(ValueError):
            await event_store.query_events(model='js61', baby_id=1, start_time=end, end_time=start)

    asyncio.run(run())


@pytest.mark.parametrize('topic', ['js61/DEVICE_001/up/property', 'js61/DEVICE_001/down/event'])
def test_event_store_rejects_other_message_routes(monkeypatch, topic):
    async def run():
        collection = MagicMock()
        collection.insert_one = AsyncMock()
        monkeypatch.setattr(mongo, 'collection', lambda name: collection)
        monkeypatch.setattr(type(mongo), 'ready', property(lambda self: True))
        resolve = AsyncMock()
        monkeypatch.setattr(type(event_store), '_resolve_baby_id', resolve)
        await event_store.insert_event(MQTTMessageContext(topic, b'{}', 1, False, 123), payload={})
        collection.insert_one.assert_not_awaited()
        resolve.assert_not_awaited()

    asyncio.run(run())


def test_chat_naive_time_is_interpreted_in_project_timezone(monkeypatch):
    async def run():
        collection = MagicMock()
        collection.update_one = AsyncMock()
        monkeypatch.setattr(mongo, 'collection', lambda name: collection)
        await event_store.save_chat('js61', {
            '_id': 'chat:test', 'created_time': datetime(2026, 12, 8, 16, 30, 15, 371000),
        })
        document = collection.update_one.await_args.args[1]['$setOnInsert']
        assert document['created_time'] == datetime(2026, 12, 8, 16, 30, 15, tzinfo=timezone.tz_info)

    asyncio.run(run())


@pytest.mark.parametrize('fail', [False, True])
def test_document_migration_targets_configured_collections_and_closes_client(monkeypatch, fail):
    async def run():
        collections = {name: MagicMock() for name in ('js61_events', 'js61_chats')}
        for collection in collections.values():
            collection.update_many = AsyncMock(return_value=MagicMock(matched_count=1, modified_count=1))
        if fail:
            collections['js61_events'].update_many.side_effect = ConnectionError('MongoDB unavailable')
        monkeypatch.setattr(mongo, 'init', AsyncMock())
        monkeypatch.setattr(mongo, 'aclose', AsyncMock())
        monkeypatch.setattr(type(mongo), 'ready', property(lambda self: True))
        monkeypatch.setattr(mongo, 'collection', collections.__getitem__)
        if fail:
            with pytest.raises(ConnectionError):
                await migrate_mongo_documents.migrate()
        else:
            await migrate_mongo_documents.migrate()
            collections['js61_chats'].update_many.assert_awaited_once()
            pipeline = collections['js61_events'].update_many.await_args.args[1]
            assert 'created_time' in pipeline[0]['$set']
            assert set(pipeline[1]['$unset']) == {'ts', 'model', 'category', 'event_id', 'toy_id'}
        mongo.aclose.assert_awaited_once()

    asyncio.run(run())
