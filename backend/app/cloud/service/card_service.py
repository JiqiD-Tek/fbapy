# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : card_service.py
@Author  : OpenAI
@Date    : 2026/12/10
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.cloud.crud.crud_card import card_dao, card_series_dao
from backend.app.cloud.model import Card, CardSeries
from backend.app.cloud.schema.device.card import (
    CreateCardParam,
    CreateCardSeriesParam,
    UpdateCardParam,
    UpdateCardSeriesParam,
)
from backend.common.exception import errors
from backend.common.pagination import paging_data


class CardService:
    @staticmethod
    async def get_card_series(*, db: AsyncSession, pk: int) -> CardSeries:
        series = await card_series_dao.get(db, pk)
        if not series:
            raise errors.NotFoundError(msg='卡片系列不存在')
        return series

    @staticmethod
    async def get_card_series_list(
        *,
        db: AsyncSession,
        name: str | None = None,
        status: int | None = None,
    ) -> dict[str, Any]:
        series_select = await card_series_dao.get_select(
            name=CardService._normalize_query_text(name),
            status=status,
        )
        return await paging_data(db, series_select)

    @staticmethod
    async def create_card_series(*, db: AsyncSession, obj: CreateCardSeriesParam) -> CardSeries:
        try:
            return await card_series_dao.create(db, obj)
        except IntegrityError:
            raise errors.ServerError(msg='创建卡片系列失败，请稍后重试') from None

    @staticmethod
    async def update_card_series(*, db: AsyncSession, pk: int, obj: UpdateCardSeriesParam) -> int:
        series = await card_series_dao.get(db, pk)
        if not series:
            raise errors.NotFoundError(msg='卡片系列不存在')

        payload = obj.model_dump(exclude_unset=True)
        if not payload:
            raise errors.RequestError(msg='更新内容不能为空')

        try:
            return await card_series_dao.update(db, pk, payload)
        except IntegrityError:
            raise errors.ServerError(msg='更新卡片系列失败，请稍后重试') from None

    @staticmethod
    async def delete_card_series(*, db: AsyncSession, pk: int) -> int:
        series = await card_series_dao.get(db, pk)
        if not series:
            raise errors.NotFoundError(msg='卡片系列不存在')

        card_result = await db.execute(sa.select(Card.id).where(Card.deleted == 0, Card.series_id == pk).limit(1))
        if card_result.scalar_one_or_none() is not None:
            raise errors.ConflictError(msg='卡片系列正在使用中，无法删除')

        try:
            return await card_series_dao.delete(db, pk)
        except IntegrityError:
            raise errors.ConflictError(msg='卡片系列正在使用中，无法删除') from None

    @staticmethod
    async def _ensure_series_exists(*, db: AsyncSession, series_id: int | None) -> None:
        if series_id is None:
            return

        series = await card_series_dao.get(db, series_id)
        if not series:
            raise errors.NotFoundError(msg='卡片系列不存在')

    @staticmethod
    async def get_card(*, db: AsyncSession, pk: int) -> Card:
        card = await card_dao.get(db, pk)
        if not card:
            raise errors.NotFoundError(msg='卡片不存在')
        return card

    @staticmethod
    async def get_card_list(
        *,
        db: AsyncSession,
        series_id: int | None = None,
        name: str | None = None,
        ndef_bytes: bytes | None = None,
        status: int | None = None,
    ) -> dict[str, Any]:
        card_select = await card_dao.get_select(
            series_id=series_id,
            name=CardService._normalize_query_text(name),
            ndef_bytes=ndef_bytes,
            status=status,
        )
        return await paging_data(db, card_select)

    @staticmethod
    async def get_cards_by_ids(
        *,
        db: AsyncSession,
        card_ids: list[int],
    ) -> Sequence[Card]:
        if not card_ids:
            return []

        ordered_card_ids = list(dict.fromkeys(card_ids))
        cards = await card_dao.get_by_ids(db, ids=ordered_card_ids, enabled_only=True)
        card_map = {int(card.id): card for card in cards}
        missing_card_ids = [card_id for card_id in ordered_card_ids if card_id not in card_map]
        if missing_card_ids:
            missing_text = ', '.join(str(card_id) for card_id in missing_card_ids)
            raise errors.NotFoundError(msg=f'卡片不存在或已禁用：{missing_text}')
        return [card_map[card_id] for card_id in ordered_card_ids]

    @staticmethod
    async def create_card(*, db: AsyncSession, obj: CreateCardParam) -> Card:
        await CardService._ensure_series_exists(db=db, series_id=obj.series_id)
        try:
            return await card_dao.create(db, obj)
        except IntegrityError:
            raise errors.ConflictError(msg='关联卡片系列已变更，请刷新后重试') from None

    @staticmethod
    async def update_card(*, db: AsyncSession, pk: int, obj: UpdateCardParam) -> int:
        card = await card_dao.get(db, pk)
        if not card:
            raise errors.NotFoundError(msg='卡片不存在')

        payload = obj.model_dump(exclude_unset=True)
        if not payload:
            raise errors.RequestError(msg='更新内容不能为空')

        if 'series_id' in payload:
            await CardService._ensure_series_exists(db=db, series_id=payload['series_id'])
        try:
            return await card_dao.update(db, pk, payload)
        except IntegrityError:
            raise errors.ConflictError(msg='关联卡片系列已变更，请刷新后重试') from None

    @staticmethod
    async def delete_card(*, db: AsyncSession, pk: int) -> int:
        card = await card_dao.get(db, pk)
        if not card:
            raise errors.NotFoundError(msg='卡片不存在')
        return await card_dao.delete(db, pk)

    @staticmethod
    def _normalize_query_text(value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


card_service: CardService = CardService()
