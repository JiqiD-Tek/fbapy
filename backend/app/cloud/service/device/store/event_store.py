from __future__ import annotations

import json

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from fastapi_pagination.api import create_page, resolve_params
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.errors import DuplicateKeyError

from backend.app.cloud.service.baby_service import baby_service
from backend.app.cloud.service.device.topic import MQTTEventRoute, parse_mqtt_topic
from backend.common.log import log
from backend.database.db import async_db_session
from backend.database.mongo import mongo
from backend.utils.timezone import timezone

if TYPE_CHECKING:
    from backend.common.mqtt import MQTTMessageContext


class EventStore:
    """按设备型号存储事件与聊天；created_time 统一使用精确到秒的 BSON Date。"""

    COLLECTIONS: ClassVar[dict[str, dict[str, str]]] = {
        'js61': {'event': 'js61_events', 'chat': 'js61_chats'},
    }
    BABY_ID_CACHE: ClassVar[dict[str, int | None]] = {}

    @classmethod
    def _normalize_text(cls, value: object, *, lowercase: bool = False) -> str | None:
        if not isinstance(value, str):
            return None

        normalized = value.strip()
        if not normalized:
            return None

        return normalized.lower() if lowercase else normalized

    @classmethod
    def cache_key(cls, did: str) -> str:
        return f'events:baby-id:{did}'

    @classmethod
    def invalidate_baby_id_cache(cls, did: str | None) -> None:
        """绑定关系变化后清除设备缓存，下次事件重新查询宝宝归属。"""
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
        """优先读取进程内缓存，缓存未命中时查询设备关联的宝宝。"""
        cache_key = cls.cache_key(did)
        if cache_key in cls.BABY_ID_CACHE:
            return cls.BABY_ID_CACHE[cache_key]

        baby_id = await cls._query_baby_id(did)
        cls.BABY_ID_CACHE[cache_key] = baby_id
        return baby_id

    @staticmethod
    def _serialize_message_payload(payload: object) -> str:
        """将业务载荷序列化为 JSON 文本，存在 payload 包装时只保存其内容。"""
        if isinstance(payload, dict):
            payload = payload.get('payload', payload)

        return json.dumps(payload, ensure_ascii=False, separators=(',', ':'))

    @classmethod
    def _resolve_service_name(cls, payload: object) -> str:
        if isinstance(payload, dict):
            service = cls._normalize_text(payload.get('service'))
            if service is not None:
                return service
        return ''

    @staticmethod
    def _resolve_toy_ids(payload: object) -> list[int]:
        """提取玩偶 ID 数组，过滤无效值并按上报顺序去重。"""
        if not isinstance(payload, dict):
            return []
        body = payload.get('payload')
        toy_ids = body.get('toy_ids', payload.get('toy_ids')) if isinstance(body, dict) else payload.get('toy_ids')
        if not isinstance(toy_ids, list):
            return []
        result = []
        for toy_id in toy_ids:
            if isinstance(toy_id, bool) or not isinstance(toy_id, (int, str)):
                continue
            try:
                toy_id = int(toy_id)
            except ValueError:
                continue
            if toy_id > 0 and toy_id not in result:
                result.append(toy_id)
        return result

    @classmethod
    def _normalize_time_filter(cls, value: datetime | str | None) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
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
        """将查询时间统一为项目时区，无时间条件时默认查询最近 30 天。"""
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
            service: str | None,
    ) -> dict[str, Any]:
        filters: dict[str, Any] = {'baby_id': baby_id}
        if start_time is not None or end_time is not None:
            time_filter: dict[str, datetime] = {}
            if start_time is not None:
                time_filter['$gte'] = start_time
            if end_time is not None:
                time_filter['$lt'] = end_time
            filters['created_time'] = time_filter
        normalized_service = cls._normalize_text(service)
        if normalized_service is not None:
            filters['service'] = normalized_service
        return filters

    @classmethod
    def _build_event_document(
            cls,
            message_ctx: MQTTMessageContext,
            route: MQTTEventRoute,
            payload: object,
            baby_id: int,
    ) -> dict[str, Any]:
        """构建设备事件文档；型号由集合名区分，文档主键由 MongoDB 自动生成。"""
        return {
            # 消息接收时间，用于时间范围查询和排序；不代表设备端的业务发生时间。
            'created_time': datetime.fromtimestamp(message_ctx.timestamp, tz=timezone.tz_info).replace(microsecond=0),
            # 入库时关联的宝宝，用于按宝宝查询事件，设备换绑后保留原归属。
            'baby_id': baby_id,
            # 设备唯一标识，用于追踪事件来源。
            'did': route.did,
            # 本次事件涉及的玩偶 ID 列表；未上报或全部无效时为空数组。
            'toy_ids': cls._resolve_toy_ids(payload),
            # 原始 MQTT 主题，保留型号、设备、消息方向及类型等路由信息，便于排查。
            'topic': message_ctx.topic,
            # 载荷外层的业务服务名称，用于筛选事件。
            'service': cls._resolve_service_name(payload),
            # JSON 格式的业务载荷文本；存在外层 payload 包装时仅保存其内容。
            'payload': cls._serialize_message_payload(payload),
        }

    @classmethod
    async def insert_event(cls, message_ctx: MQTTMessageContext, *, payload: object) -> None:
        """按型号保存一条 MQTT 事件；MongoDB 未启用或无法确定宝宝时跳过。"""

        if not mongo.ready:
            return

        route = parse_mqtt_topic(message_ctx.topic)
        if route is None or route.direction != 'up' or route.category != 'event':
            log.debug('消息不是设备上行事件，跳过写入：topic={}', message_ctx.topic)
            return

        if route.model not in cls.COLLECTIONS:
            log.debug('未找到对应的数据模型，跳过写入：model={}', route.model)
            return

        baby_id = await cls._resolve_baby_id(route.did)
        if baby_id is None:
            log.debug('未找到设备对应的宝宝 ID，跳过写入：did={}', route.did)
            return

        document = cls._build_event_document(message_ctx, route, payload, baby_id)
        await cls._collection(route.model, 'event').insert_one(document)

    @classmethod
    async def query_events(
            cls,
            *,
            model: str,
            baby_id: int,
            start_time: datetime | str | None = None,
            end_time: datetime | str | None = None,
            service: str | None = None,
            limit: int = 100,
    ) -> list[dict[str, object]]:
        """按宝宝和业务名称查询 [start_time, end_time) 内的事件，最多返回 limit 条。"""

        if limit <= 0:
            raise ValueError('查询条数必须大于 0')

        if model.strip().lower() not in cls.COLLECTIONS or not mongo.ready:
            return []

        range_start, range_end = cls._resolve_time_range(start_time=start_time, end_time=end_time)
        filters = cls._build_query_filters(
            baby_id=baby_id,
            start_time=range_start,
            end_time=range_end,
            service=service,
        )
        collection = cls._collection(model, 'event')
        # 只读取接口和报告需要的字段。
        projection = {'_id': 0, 'created_time': 1, 'did': 1, 'toy_ids': 1, 'topic': 1, 'service': 1, 'payload': 1}
        cursor = collection.find(filters, projection).sort([('created_time', -1)]).limit(limit)
        return await cursor.to_list()

    @classmethod
    async def save_chat(cls, model: str, document: dict[str, Any]) -> None:
        """以固定文档 ID 幂等写入一轮聊天，重试保留首次成功写入的内容。"""
        collection = cls._collection(model, 'chat')
        created_time = document['created_time']
        if created_time.tzinfo is None:
            created_time = created_time.replace(tzinfo=timezone.tz_info)
        document = {**document, 'created_time': created_time.replace(microsecond=0)}
        try:
            await collection.update_one({'_id': document['_id']}, {'$setOnInsert': document}, upsert=True)
        except DuplicateKeyError:
            # 并发补写同一事件时，另一请求可能已经完成插入。
            if await collection.find_one({'_id': document['_id']}) is None:
                raise

    @classmethod
    async def get_chat_page(cls, *, model: str, did: str, baby_id: int | None = None) -> dict[str, Any]:
        """按设备分页读取聊天，使用时间及文档 ID 保持排序稳定。"""
        params = resolve_params()
        raw = params.to_raw_params().as_limit_offset()
        filters: dict[str, Any] = {'did': did}
        if baby_id is not None:
            filters['baby_id'] = baby_id
        collection = cls._collection(model, 'chat')
        total = await collection.count_documents(filters)
        cursor = collection.find(filters).sort([('created_time', -1), ('_id', -1)])
        if raw.offset:
            cursor = cursor.skip(raw.offset)
        if raw.limit is not None:
            cursor = cursor.limit(raw.limit)
        documents = await cursor.to_list()
        items = []
        for document in documents:
            document['id'] = document.pop('_id')
            items.append(document)
        return create_page(items, total=total, params=params).model_dump()

    @classmethod
    async def query_chats(
            cls, *, baby_id: int, start_time: datetime, end_time: datetime, model: str = 'js61',
    ) -> list[tuple[datetime, dict[str, Any]]]:
        """按宝宝查询左闭右开的时间范围，供报告统计连续周期的数据。"""
        cursor = cls._collection(model, 'chat').find(
            {'baby_id': baby_id, 'created_time': {'$gte': start_time, '$lt': end_time}},
            {'created_time': 1, 'content': 1},
        ).sort([('created_time', -1), ('_id', -1)])
        return [(document['created_time'], document['content']) async for document in cursor]

    @classmethod
    def _collection(cls, model: str, kind: Literal['event', 'chat']) -> AsyncCollection[dict[str, Any]]:
        """统一解析型号和数据类型；集合缺少配置时交由调用方处理异常。"""
        name = cls.COLLECTIONS.get(model.strip().lower(), {}).get(kind)
        if name is None:
            log.warning('设备 MongoDB 集合未配置，model={}，kind={}', model, kind)
            raise ValueError(f'未配置集合：model={model}, kind={kind}')
        return mongo.collection(name)


event_store = EventStore()
