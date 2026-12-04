from __future__ import annotations

import asyncio
import json
import uuid

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, ClassVar

from backend.app.cloud.service.baby_service import baby_service
from backend.app.cloud.service.device.topic import MQTTEventRoute, parse_mqtt_topic
from backend.common.log import log
from backend.database.db import async_db_session
from backend.database.mongo import mongo
from backend.utils.timezone import timezone

if TYPE_CHECKING:
    from backend.common.mqtt import MQTTMessageContext


class EventStore:
    """Store MQTT device events in MongoDB and provide query access."""

    COLLECTIONS: ClassVar[dict[str, str]] = {'js61': 'js61_events'}
    BABY_ID_CACHE: ClassVar[dict[str, int | None]] = {}
    DID_LOCKS: ClassVar[dict[str, asyncio.Lock]] = {}

    MAX_PAYLOAD_CHARS = 4096
    MAX_QUERY_ROWS = 50000

    @classmethod
    def _normalize_text(cls, value: str | None, *, lowercase: bool = False) -> str | None:
        if value is None:
            return None

        normalized = value.strip()
        if not normalized:
            return None

        return normalized.lower() if lowercase else normalized

    @classmethod
    async def create_indexes(cls) -> None:
        if mongo.ready:
            for name in cls.COLLECTIONS.values():
                await mongo.collection(name).create_index([('baby_id', 1), ('ts', -1)])

    @classmethod
    def cache_key(cls, did: str) -> str:
        return f'timeseries:baby-id:{did}'

    @classmethod
    def invalidate_baby_id_cache(cls, did: str | None) -> None:
        normalized_did = cls._normalize_text(did)
        if normalized_did is not None:
            cls.BABY_ID_CACHE.pop(cls.cache_key(normalized_did), None)

    @classmethod
    async def _query_baby_id(cls, did: str) -> int | None:
        async with async_db_session() as db:
            baby = await baby_service.get_by_device_did(db=db, did=did)
            return baby.id if baby is not None else None

    @classmethod
    async def _resolve_baby_id(cls, did: str) -> int | None:
        cache_key = cls.cache_key(did)
        if cache_key in cls.BABY_ID_CACHE:
            return cls.BABY_ID_CACHE[cache_key]

        lock = cls.DID_LOCKS.setdefault(did, asyncio.Lock())
        async with lock:
            if cache_key not in cls.BABY_ID_CACHE:
                cls.BABY_ID_CACHE[cache_key] = await cls._query_baby_id(did)
            return cls.BABY_ID_CACHE[cache_key]

    @classmethod
    def _serialize_message_payload(cls, topic: str, payload: object) -> str:
        if isinstance(payload, dict):
            payload = payload.get('payload', payload)

        text = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        if len(text) > cls.MAX_PAYLOAD_CHARS:
            log.debug('事件载荷过长，将截断：topic={}, payload={}', topic, text)
            return text[: cls.MAX_PAYLOAD_CHARS - 3] + '...'
        return text

    @classmethod
    def _resolve_service_name(cls, payload: object) -> str:
        if isinstance(payload, dict):
            service = cls._normalize_text(payload.get('service'))
            if service is not None:
                return service
        return 'mqtt'

    @classmethod
    def _normalize_time_filter(cls, value: datetime | str | None) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, str):
            return timezone.from_str(value)
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.tz_info)
        return timezone.from_datetime(value)

    @classmethod
    def _resolve_time_range(
            cls,
            *,
            start_time: datetime | str | None,
            end_time: datetime | str | None,
    ) -> tuple[datetime | None, datetime | None]:
        normalized_start = cls._normalize_time_filter(start_time)
        normalized_end = cls._normalize_time_filter(end_time)
        if normalized_start is None and normalized_end is None:
            normalized_start = timezone.now() - timedelta(days=30)
        if normalized_start is not None and normalized_end is not None and normalized_start > normalized_end:
            raise ValueError('开始时间必须早于或等于结束时间')
        return normalized_start, normalized_end

    @classmethod
    def _build_query_filters(
            cls,
            *,
            baby_id: int,
            start_time: datetime | None,
            end_time: datetime | None,
            category: str | None,
            service: str | None,
    ) -> dict[str, Any]:
        filters: dict[str, Any] = {'baby_id': baby_id}
        if start_time is not None or end_time is not None:
            time_filter: dict[str, datetime] = {}
            if start_time is not None:
                time_filter['$gte'] = start_time
            if end_time is not None:
                time_filter['$lte'] = end_time
            filters['ts'] = time_filter
        for field_name, field_value in (('category', category), ('service', service)):
            normalized_value = cls._normalize_text(field_value)
            if normalized_value is not None:
                filters[field_name] = normalized_value
        return filters

    @classmethod
    def _build_event_document(
            cls,
            message_ctx: MQTTMessageContext,
            route: MQTTEventRoute,
            payload: object,
            event_id: str,
            baby_id: int,
            model: str,
    ) -> dict[str, Any]:
        return {
            '_id': event_id,
            'model': model,
            'ts': datetime.fromtimestamp(message_ctx.timestamp, tz=timezone.tz_info),
            'event_id': event_id,
            'baby_id': baby_id,
            'did': route.did,
            'category': route.category,
            'service': cls._resolve_service_name(payload),
            'topic': message_ctx.topic,
            'payload': cls._serialize_message_payload(message_ctx.topic, payload),
        }

    @classmethod
    async def insert(cls, message_ctx: MQTTMessageContext, *, payload: object) -> None:
        """Insert one MQTT event into the model-specific MongoDB collection."""

        if not mongo.ready:
            return

        route = parse_mqtt_topic(message_ctx.topic)
        if route is None:
            log.debug('消息主题无效，跳过写入：topic={}', message_ctx.topic)
            return

        collection_name = cls.COLLECTIONS.get(route.model)
        if collection_name is None:
            log.debug('未找到对应的数据模型，跳过写入：model={}', route.model)
            return

        baby_id = await cls._resolve_baby_id(route.did)
        if baby_id is None:
            log.debug('未找到设备对应的宝宝 ID，跳过写入：did={}', route.did)
            return

        document = cls._build_event_document(
            message_ctx, route, payload, uuid.uuid4().hex, baby_id, route.model,
        )
        await mongo.collection(collection_name).insert_one(document)

    @classmethod
    async def query(
            cls,
            *,
            model: str,
            baby_id: int,
            start_time: datetime | str | None = None,
            end_time: datetime | str | None = None,
            category: str | None = None,
            service: str | None = None,
            limit: int = 10000,
    ) -> list[dict[str, object]]:
        """Query MQTT events for a baby from MongoDB."""

        collection_name = cls.COLLECTIONS.get(model.strip().lower())
        if collection_name is None or not mongo.ready:
            return []

        range_start, range_end = cls._resolve_time_range(start_time=start_time, end_time=end_time)
        filters = cls._build_query_filters(
            baby_id=baby_id,
            start_time=range_start,
            end_time=range_end,
            category=category,
            service=service,
        )
        safe_limit = max(1, min(limit, cls.MAX_QUERY_ROWS))
        collection = mongo.collection(collection_name)
        cursor = collection.find(filters, {'_id': 0, 'model': 0, 'baby_id': 0}).sort('ts', -1).limit(safe_limit)
        return await cursor.to_list()
