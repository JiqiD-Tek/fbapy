from __future__ import annotations

import json

from dataclasses import asdict, dataclass, replace
from typing import Any, ClassVar

from backend.app.cloud.service.device.topic import MQTTEventRoute
from backend.common.log import log
from backend.database.redis import redis_client


@dataclass(frozen=True, slots=True)
class StateSnapshot:
    """设备最新属性与最近消息时间，未上报的属性保留为空。"""

    did: str
    model: str
    timestamp: int
    online: int | None = None
    battery: int | None = None
    volume: int | None = None
    light: int | None = None
    storage: dict | None = None
    sleep: dict | None = None
    repeat_mode: int | None = None


class SnapStore:
    """设备当前状态的 Redis 快照存储。"""

    STATE_REDIS_PREFIX: ClassVar[str] = 'fba:device:state'
    STATE_TTL_SECONDS: ClassVar[int] = 60 * 60 * 24
    STATE_FIELDS: ClassVar[tuple[str, ...]] = (
        'online',
        'battery',
        'volume',
        'light',
        'storage',
        'sleep',
        'repeat_mode',
    )

    @classmethod
    def _cache_key(cls, did: str) -> str:
        return f'{cls.STATE_REDIS_PREFIX}:{did}'

    @classmethod
    def _prepare_payload(cls, payload: Any) -> Any:
        if isinstance(payload, str):
            text = payload.strip()
            if not text:
                return None
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text

        return payload

    @classmethod
    def _coerce_int(cls, value: Any) -> int | None:
        if value is None:
            return None
        return int(value)

    @staticmethod
    def _coerce_text(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @classmethod
    def _extract_state_patch(cls, payload: Any) -> dict[str, Any]:
        """只提取允许更新的状态字段，保留零值并忽略缺失字段。"""
        if not isinstance(payload, dict):
            return {}

        patch: dict[str, Any] = {}

        if (online := cls._coerce_int(payload.get('online'))) is not None:
            patch['online'] = online

        if (battery := cls._coerce_int(payload.get('battery'))) is not None:
            patch['battery'] = battery

        if (volume := cls._coerce_int(payload.get('volume'))) is not None:
            patch['volume'] = volume

        if (light := cls._coerce_int(payload.get('light'))) is not None:
            patch['light'] = light

        if (storage := payload.get('storage')) is not None:
            patch['storage'] = storage

        if (sleep := payload.get('sleep')) is not None:
            patch['sleep'] = sleep

        if (repeat_mode := cls._coerce_int(payload.get('repeat_mode'))) is not None:
            patch['repeat_mode'] = repeat_mode

        return patch

    @classmethod
    def _deserialize_snapshot(cls, data: Any) -> StateSnapshot | None:
        if not isinstance(data, dict):
            return None

        did = cls._coerce_text(data.get('did'))
        model = cls._coerce_text(data.get('model'))
        timestamp = cls._coerce_int(data.get('timestamp'))
        if did is None or model is None or timestamp is None:
            return None

        return StateSnapshot(
            did=did,
            model=model,
            timestamp=timestamp,
            online=cls._coerce_int(data.get('online')),
            battery=cls._coerce_int(data.get('battery')),
            volume=cls._coerce_int(data.get('volume')),
            light=cls._coerce_int(data.get('light')),
            storage=data.get('storage'),
            sleep=data.get('sleep'),
            repeat_mode=cls._coerce_int(data.get('repeat_mode')),
        )

    @classmethod
    def _merge_snapshot(
            cls,
            *,
            did: str,
            model: str,
            current: StateSnapshot | None,
            patch: dict[str, Any],
            timestamp: float | None,
    ) -> StateSnapshot:
        """将本次上报合并进已有快照，未上报的属性沿用已有值。"""
        resolved_timestamp = int(float(timestamp)) if timestamp is not None else (current.timestamp if current else 0)
        base = current or StateSnapshot(
            did=did,
            model=model.lower(),
            timestamp=resolved_timestamp,
        )
        return replace(
            base,
            did=did,
            model=model.lower(),
            timestamp=resolved_timestamp,
            **{key: value for key, value in patch.items() if key in cls.STATE_FIELDS and value is not None},
        )

    @classmethod
    async def _load_snapshot(cls, did: str) -> StateSnapshot | None:
        """读取缓存快照，损坏的 JSON 或字段值按缓存未命中处理。"""
        raw = await redis_client.get(cls._cache_key(did))
        if not raw:
            return None
        try:
            return cls._deserialize_snapshot(json.loads(raw))
        except Exception:
            log.opt(exception=True).warning('解析设备快照失败，did={}', did)
            return None

    @classmethod
    async def _save_snapshot(cls, snapshot: StateSnapshot) -> None:
        """刷新 Redis 快照及其有效期。"""
        await redis_client.set(
            cls._cache_key(snapshot.did),
            json.dumps(asdict(snapshot), ensure_ascii=False, default=str),
            ex=cls.STATE_TTL_SECONDS,
        )

    @classmethod
    async def update(cls, *, route: MQTTEventRoute, payload: Any, timestamp: float | None = None) -> None:
        """更新属性和最近消息时间，同时支持直接属性与 payload 包装的上报。"""
        if not route.did:
            return

        current = await cls._load_snapshot(route.did)
        prepared_payload = cls._prepare_payload(payload)
        if isinstance(prepared_payload, dict):
            prepared_payload = cls._prepare_payload(prepared_payload.get('payload', prepared_payload))
        patch = cls._extract_state_patch(prepared_payload)
        snapshot = cls._merge_snapshot(
            did=route.did,
            model=route.model,
            current=current,
            patch=patch,
            timestamp=timestamp,
        )

        try:
            await cls._save_snapshot(snapshot)
        except Exception:
            log.opt(exception=True).warning('保存设备属性快照失败，did={}，model={}', route.did, route.model)

    @classmethod
    async def touch(cls, *, route: MQTTEventRoute, timestamp: float | None = None) -> None:
        """设备事件到达时只刷新消息时间和快照有效期，保留已有属性。"""
        if not route.did:
            return

        current = await cls._load_snapshot(route.did)
        snapshot = cls._merge_snapshot(
            did=route.did,
            model=route.model,
            current=current,
            patch={},
            timestamp=timestamp,
        )

        try:
            await cls._save_snapshot(snapshot)
        except Exception:
            log.opt(exception=True).warning('刷新设备快照时间失败，did={}，model={}', route.did, route.model)

    @classmethod
    async def get(cls, did: str) -> dict[str, Any] | None:
        """返回最新快照，缓存不存在或无法解析时返回 None。"""
        snapshot = await cls._load_snapshot(did)
        if snapshot is None:
            return None
        return asdict(snapshot)
