import json

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa

from sqlalchemy import Select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy_crud_plus import CRUDPlus

from backend.app.cloud.model import Script
from backend.app.cloud.schema.resource.script import CreateScriptParam, UpdateScriptParam
from backend.common.enums import DataBaseType
from backend.core.conf import settings


class CRUDScript(CRUDPlus[Script]):
    async def get(self, db: AsyncSession, pk: int) -> Script | None:
        return await self.select_model(db, pk)

    async def get_random(
        self,
        db: AsyncSession,
        *,
        scene: str,
        toy_ids: list[int],
    ) -> Script | None:
        """随机返回完全匹配场景和玩偶集合的可播放剧本，不限制归属。"""
        is_postgresql = settings.DATABASE_TYPE == DataBaseType.postgresql
        toy_count = (
            sa.func.jsonb_array_length(sa.cast(self.model.toy_ids, postgresql.JSONB))
            if is_postgresql else sa.func.JSON_LENGTH(self.model.toy_ids)
        )
        random_order = sa.func.random() if is_postgresql else sa.func.rand()
        stmt = sa.select(self.model).where(
            self.model.deleted == 0,
            self.model.scene == scene,
            self.model.resource_type == 0,
            self.model.play_url.is_not(None),
            sa.func.trim(self.model.play_url) != '',
            # AI 生成的剧本默认是草稿；音频就绪后也允许随机播放。
            sa.or_(
                self.model.status == 1,
                sa.and_(self.model.author == 'AI', self.model.status == 0),
            ),
            self._build_json_array_contains_condition(self.model.toy_ids, toy_ids),
            toy_count == len(toy_ids),
        ).order_by(random_order).limit(1)
        return await db.scalar(stmt)

    async def get_select(
        self,
        title: str | None,
        author: str | None,
        status: int | None,
        baby_id: int | None = None,
        favorite: int | None = None,
        album_id: int | None = None,
        content_types: list[int] | None = None,
        resource_type: int | None = None,
        scene: str | None = None,
    ) -> Select:
        filters = {}

        if title is not None:
            filters['title__like'] = f'%{title}%'
        if author is not None:
            filters['author__like'] = f'%{author}%'
        if status is not None:
            filters['status'] = status
        if baby_id is not None:
            filters['baby_id'] = baby_id
        if favorite is not None:
            filters['favorite'] = favorite
        if album_id is not None:
            filters['album_id'] = album_id
        if resource_type is not None:
            filters['resource_type'] = resource_type
        if scene is not None:
            filters['scene'] = scene

        stmt = await self.select_order('id', 'desc', **filters)

        if content_types:
            stmt = stmt.where(self._build_json_array_contains_condition(self.model.content_types, content_types))
        return stmt

    @staticmethod
    def _build_json_array_contains_condition(
            column: InstrumentedAttribute,
            values: list[int],
    ) -> sa.ColumnElement[bool]:
        if settings.DATABASE_TYPE == DataBaseType.postgresql:
            return sa.cast(column, postgresql.JSONB).contains(values)
        return sa.func.JSON_CONTAINS(column, json.dumps(values)) == 1

    async def create(self, db: AsyncSession, obj: CreateScriptParam) -> Script:
        return await self.create_model(db, obj, flush=True)

    async def update(self, db: AsyncSession, pk: int, obj: UpdateScriptParam | dict) -> int:
        return await self.update_model(db, pk, obj)

    async def delete(self, db: AsyncSession, pk: int) -> int:
        return await self.delete_model_by_column(db, allow_multiple=True, id=pk)

    async def count_by_album_id(self, db: AsyncSession, album_id: int) -> int:
        return await self.count(db, album_id=album_id)

    async def get_generated_topics_by_time_range(
            self,
            db: AsyncSession,
            *,
            baby_id: int,
            start_time: datetime,
            end_time: datetime,
            limit: int | None = None,
    ) -> Sequence[tuple[datetime, str | None]]:
        stmt = (
            sa.select(self.model.created_time, self.model.remark)
            .where(
                self.model.deleted == 0,
                self.model.baby_id == baby_id,
                self.model.created_time >= start_time,
                self.model.created_time < end_time,
            )
            .order_by(self.model.created_time.desc(), self.model.id.desc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await db.execute(stmt)
        return result.tuples().all()

script_dao: CRUDScript = CRUDScript(Script)
