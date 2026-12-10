# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : card.py
@Author  : OpenAI
@Date    : 2026/12/10
"""

from typing import Annotated

from fastapi import APIRouter, Path, Query

from backend.app.cloud.schema.device.card import (
    CardSeriesInfo,
    CreateCardParam,
    CreateCardSeriesParam,
    GetCardDetail,
    GetCardSeriesDetail,
    UpdateCardParam,
    UpdateCardSeriesParam,
)
from backend.app.cloud.schema.ndef import CardNdefBytes
from backend.app.cloud.service.card_service import card_service
from backend.common.pagination import DependsPagination, PageData
from backend.common.response.response_schema import ResponseModel, ResponseSchemaModel, response_base
from backend.common.security.auth import DependsDeviceOrJwtAuth
from backend.common.security.jwt import DependsJwtAuth
from backend.database.db import CurrentSession, CurrentSessionTransaction

router = APIRouter()


@router.get('/series', summary='分页获取卡片系列列表', dependencies=[DependsJwtAuth, DependsPagination])
async def get_card_series_paginated(
    db: CurrentSession,
    name: Annotated[str | None, Query(description='卡片系列名称')] = None,
    status: Annotated[int | None, Query(ge=0, le=1, description='状态')] = None,
) -> ResponseSchemaModel[PageData[GetCardSeriesDetail]]:
    page_data = await card_service.get_card_series_list(
        db=db,
        name=name,
        status=status,
    )
    page_data['items'] = [GetCardSeriesDetail.model_validate(item) for item in page_data['items']]
    return response_base.success(data=page_data)


@router.get('/series/{pk}', summary='获取卡片系列详情', dependencies=[DependsJwtAuth])
async def get_card_series(
    db: CurrentSession,
    pk: Annotated[int, Path(gt=0, description='卡片系列 ID')],
) -> ResponseSchemaModel[GetCardSeriesDetail]:
    series = await card_service.get_card_series(db=db, pk=pk)
    return response_base.success(data=GetCardSeriesDetail.model_validate(series))


@router.post('/series', summary='创建卡片系列', dependencies=[DependsJwtAuth])
async def create_card_series(
    db: CurrentSessionTransaction,
    obj: CreateCardSeriesParam,
) -> ResponseSchemaModel[GetCardSeriesDetail]:
    series = await card_service.create_card_series(db=db, obj=obj)
    return response_base.success(data=GetCardSeriesDetail.model_validate(series))


@router.put('/series/{pk}', summary='更新卡片系列', dependencies=[DependsJwtAuth])
async def update_card_series(
    db: CurrentSessionTransaction,
    pk: Annotated[int, Path(gt=0, description='卡片系列 ID')],
    obj: UpdateCardSeriesParam,
) -> ResponseModel:
    count = await card_service.update_card_series(db=db, pk=pk, obj=obj)
    if count > 0:
        return response_base.success()
    return response_base.fail()


@router.delete('/series/{pk}', summary='删除卡片系列', dependencies=[DependsJwtAuth])
async def delete_card_series(
    db: CurrentSessionTransaction,
    pk: Annotated[int, Path(gt=0, description='卡片系列 ID')],
) -> ResponseModel:
    count = await card_service.delete_card_series(db=db, pk=pk)
    if count > 0:
        return response_base.success()
    return response_base.fail()


@router.get('', summary='分页获取卡片列表', dependencies=[DependsJwtAuth, DependsPagination])
async def get_card_paginated(
    db: CurrentSession,
    series_id: Annotated[int | None, Query(gt=0, description='卡片系列 ID')] = None,
    name: Annotated[str | None, Query(description='卡片名称')] = None,
    ndef_bytes: Annotated[
        CardNdefBytes | None, Query(description='NDEF TLV 十六进制（含 FE、自动去除填充零，最大 128 字节）')
    ] = None,
    status: Annotated[int | None, Query(ge=0, le=1, description='状态')] = None,
) -> ResponseSchemaModel[PageData[GetCardDetail]]:
    page_data = await card_service.get_card_list(
        db=db,
        series_id=series_id,
        name=name,
        ndef_bytes=ndef_bytes,
        status=status,
    )
    page_data['items'] = [GetCardDetail.model_validate(item) for item in page_data['items']]
    return response_base.success(data=page_data)


@router.post('', summary='创建卡片', dependencies=[DependsJwtAuth])
async def create_card(
    db: CurrentSessionTransaction,
    obj: CreateCardParam,
) -> ResponseSchemaModel[GetCardDetail]:
    card = await card_service.create_card(db=db, obj=obj)
    return response_base.success(data=GetCardDetail.model_validate(card))


@router.get('/batch', summary='设备批量获取卡片信息', dependencies=[DependsDeviceOrJwtAuth])
async def get_cards_by_ids(
    db: CurrentSession,
    card_ids: Annotated[
        list[Annotated[int, Query(gt=0)]], Query(min_length=1, max_length=100, description='卡片 ID 列表')
    ],
) -> ResponseSchemaModel[list[GetCardDetail]]:
    cards = await card_service.get_cards_by_ids(db=db, card_ids=card_ids)
    return response_base.success(data=[GetCardDetail.model_validate(card) for card in cards])


@router.get('/{pk}', summary='获取卡片详情', dependencies=[DependsDeviceOrJwtAuth])
async def get_card(
    db: CurrentSession,
    pk: Annotated[int, Path(gt=0, description='卡片 ID')],
) -> ResponseSchemaModel[GetCardDetail]:
    card = await card_service.get_card(db=db, pk=pk)
    series = None
    if card.series_id is not None:
        series = await card_service.get_card_series(db=db, pk=card.series_id)
    data = GetCardDetail.model_validate(card).model_copy(
        update={
            'series': CardSeriesInfo.model_validate(series) if series is not None else None,
        },
    )
    return response_base.success(data=data)


@router.put('/{pk}', summary='更新卡片', dependencies=[DependsJwtAuth])
async def update_card(
    db: CurrentSessionTransaction,
    pk: Annotated[int, Path(gt=0, description='卡片 ID')],
    obj: UpdateCardParam,
) -> ResponseModel:
    count = await card_service.update_card(db=db, pk=pk, obj=obj)
    if count > 0:
        return response_base.success()
    return response_base.fail()


@router.delete('/{pk}', summary='删除卡片', dependencies=[DependsJwtAuth])
async def delete_card(
    db: CurrentSessionTransaction,
    pk: Annotated[int, Path(gt=0, description='卡片 ID')],
) -> ResponseModel:
    count = await card_service.delete_card(db=db, pk=pk)
    if count > 0:
        return response_base.success()
    return response_base.fail()
