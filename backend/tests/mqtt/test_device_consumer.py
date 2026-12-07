from __future__ import annotations

import asyncio

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.cloud.service.device.consumer import MQTTConsumer
from backend.app.cloud.service.device.store.snap_store import SnapStore
from backend.app.cloud.service.device.topic import parse_mqtt_topic
from backend.app.cloud.service.device.store.event_store import event_store
from backend.common.mqtt import MQTTMessageContext
from backend.database.mongo import mongo


def _message(topic: str, payload: bytes) -> MQTTMessageContext:
    return MQTTMessageContext(
        topic=topic,
        payload=payload,
        qos=1,
        retain=False,
        timestamp=123.0,
    )


def test_parse_device_mqtt_topic() -> None:
    route = parse_mqtt_topic('JS61/DEVICE_001/up/property')

    assert route is not None
    assert route.model == 'js61'
    assert route.did == 'DEVICE_001'
    assert route.direction == 'up'
    assert route.category == 'property'
    assert parse_mqtt_topic('JS61/DEVICE_001/up/unknown') is None


def test_event_store_collections_and_generated_mongo_id(monkeypatch: Any) -> None:
    async def run() -> None:
        events = MagicMock()
        events.insert_one = AsyncMock()
        chats = MagicMock()
        collections = {'js61_events': events, 'js61_chats': chats}
        monkeypatch.setattr(mongo, 'collection', collections.__getitem__)
        monkeypatch.setattr(type(mongo), 'ready', property(lambda self: True))
        monkeypatch.setattr(type(event_store), '_query_baby_id', AsyncMock(return_value=123))
        monkeypatch.setattr(type(event_store), 'BABY_ID_CACHE', {})

        assert event_store._collection(' JS61 ', 'event') is events
        assert event_store._collection('js61', 'chat') is chats
        with pytest.raises(ValueError):
            event_store._collection('unsupported', 'chat')

        message = _message('js61/DEVICE_001/up/event', b'{}')
        await event_store.insert_event(message, payload={'service': 'play'})
        document = events.insert_one.await_args.args[0]
        assert '_id' not in document
        assert document['did'] == 'DEVICE_001' and document['baby_id'] == 123
        assert document['event_id']
        assert await event_store._resolve_baby_id('DEVICE_001') == 123
        event_store._query_baby_id.assert_awaited_once()
        event_store.invalidate_baby_id_cache('DEVICE_001')
        assert await event_store._resolve_baby_id('DEVICE_001') == 123
        assert event_store._query_baby_id.await_count == 2

    asyncio.run(run())


def test_device_consumer_routes_property_and_event(monkeypatch: Any) -> None:
    async def run() -> None:
        update = AsyncMock()
        touch = AsyncMock()
        insert = AsyncMock()
        monkeypatch.setattr(SnapStore, 'update', update)
        monkeypatch.setattr(SnapStore, 'touch', touch)
        monkeypatch.setattr(event_store, 'insert_event', insert)

        consumer = MQTTConsumer()
        property_message = _message('js61/DEVICE_001/up/property', b'{"battery": 80}')
        event_message = _message('js61/DEVICE_001/up/event', b'{"service": "play"}')

        await consumer.handle_message(property_message)
        await consumer.handle_message(event_message)

        update.assert_awaited_once()
        property_call = update.await_args.kwargs
        assert property_call['route'].did == 'DEVICE_001'
        assert property_call['payload'] == {'battery': 80}
        assert property_call['timestamp'] == 123.0

        touch.assert_awaited_once()
        insert.assert_awaited_once_with(event_message, payload={'service': 'play'})

    asyncio.run(run())
