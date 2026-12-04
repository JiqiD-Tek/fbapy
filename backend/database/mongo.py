from __future__ import annotations

from typing import Any

from bson.codec_options import CodecOptions
from pymongo import AsyncMongoClient
from pymongo.asynchronous.collection import AsyncCollection

from backend.core.conf import settings
from backend.utils.timezone import timezone


class MongoDB:
    def __init__(self) -> None:
        self._client: AsyncMongoClient | None = None

    @property
    def ready(self) -> bool:
        return self._client is not None

    async def init(self) -> None:
        if self.ready or not settings.MONGODB_ENABLED:
            return

        client = AsyncMongoClient(
            host=settings.MONGODB_HOST,
            port=settings.MONGODB_PORT,
            username=settings.MONGODB_USER or None,
            password=settings.MONGODB_PASSWORD or None,
            authSource=settings.MONGODB_AUTH_SOURCE,
            timeoutMS=int(settings.MONGODB_TIMEOUT_SECONDS * 1000),
        )
        try:
            await client.admin.command('ping')
        except BaseException:
            await client.close()
            raise
        self._client = client

    def collection(self, name: str) -> AsyncCollection[dict[str, Any]]:
        if self._client is None:
            raise RuntimeError('MongoDB client is not initialized')
        return self._client[settings.MONGODB_DATABASE].get_collection(
            name, codec_options=CodecOptions(tz_aware=True, tzinfo=timezone.tz_info),
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None


mongo = MongoDB()
