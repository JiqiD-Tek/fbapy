# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : crud_card.py
@Author  : OpenAI
@Date    : 2026/12/10
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.app.cloud.model import Card, CardSeries
from backend.app.cloud.schema.device.card import (
    CreateCardParam,
    CreateCardSeriesParam,
    UpdateCardParam,
    UpdateCardSeriesParam,
)
from backend.common.security.ndef import NdefParser


class CRUDCardSeries(CRUDPlus[CardSeries]):
    async def get(self, db: AsyncSession, pk: int) -> CardSeries | None:
        stmt = sa.select(self.model).where(self.model.deleted == 0, self.model.id == pk).limit(1)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_select(
        self,
        *,
        name: str | None,
        status: int | None,
    ) -> Select:
        stmt = sa.select(self.model).where(self.model.deleted == 0)

        if name is not None:
            stmt = stmt.where(self.model.name.like(f'%{name}%'))
        if status is not None:
            stmt = stmt.where(self.model.status == status)

        return stmt.order_by(self.model.sort.asc(), self.model.id.desc())

    async def create(self, db: AsyncSession, obj: CreateCardSeriesParam) -> CardSeries:
        return await self.create_model(db, obj, flush=True)

    async def update(self, db: AsyncSession, pk: int, obj: UpdateCardSeriesParam | dict[str, Any]) -> int:
        return await self.update_model(db, pk, obj)

    async def delete(self, db: AsyncSession, pk: int) -> int:
        return await self.delete_model_by_column(db, allow_multiple=True, id=pk)


class CRUDCard(CRUDPlus[Card]):
    async def get(self, db: AsyncSession, pk: int) -> Card | None:
        return await self.select_model(db, pk, deleted=0)

    async def get_by_ids(
        self,
        db: AsyncSession,
        *,
        ids: Sequence[int],
        enabled_only: bool = False,
    ) -> Sequence[Card]:
        if not ids:
            return []

        stmt = sa.select(self.model).where(self.model.deleted == 0, self.model.id.in_(ids))
        if enabled_only:
            stmt = stmt.where(self.model.status == 1)
        result = await db.execute(stmt)
        return result.scalars().all()

    async def get_select(
        self,
        *,
        series_id: int | None,
        name: str | None,
        ndef_bytes: bytes | None,
        status: int | None,
    ) -> Select:
        stmt = sa.select(self.model).where(self.model.deleted == 0)

        if series_id is not None:
            stmt = stmt.where(self.model.series_id == series_id)
        if name is not None:
            stmt = stmt.where(self.model.name.like(f'%{name}%'))
        if ndef_bytes is not None:
            tlv = NdefParser.normalize(ndef_bytes)
            # 兼容历史完整用户区镜像和新的有效 TLV 存储。
            stmt = stmt.where(self.model.ndef_bytes.in_((tlv, tlv.ljust(128, b'\x00'))))
        if status is not None:
            stmt = stmt.where(self.model.status == status)

        return stmt.order_by(self.model.sort.asc(), self.model.id.desc())

    async def create(self, db: AsyncSession, obj: CreateCardParam) -> Card:
        return await self.create_model(db, obj, flush=True)

    async def update(self, db: AsyncSession, pk: int, obj: UpdateCardParam | dict[str, Any]) -> int:
        return await self.update_model(db, pk, obj)

    async def delete(self, db: AsyncSession, pk: int) -> int:
        return await self.delete_model_by_column(db, allow_multiple=True, id=pk)


card_series_dao: CRUDCardSeries = CRUDCardSeries(CardSeries)
card_dao: CRUDCard = CRUDCard(Card)
