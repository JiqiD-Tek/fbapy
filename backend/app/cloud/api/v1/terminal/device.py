# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : app.py
@Author  : guhua@jiqid.com
@Date    : 2025/11/25 11:20
"""

from typing import Annotated

from fastapi import APIRouter, Path, Query, Request

from backend.common.mqtt import MQTTDependency
from backend.app.cloud.schema.baby import DeviceBabyParam, GetBabyDetail
from backend.app.cloud.schema.device.device import (
    DeviceCommandRequest,
    DeviceToyUnlockParam,
    GetDeviceBindStateDetail,
    GetDeviceDetail,
    DeviceToyListItem,
    UpdateDeviceParam, UpdateFirmwareParam,
)
from backend.app.cloud.schema.device.device_state import GetDeviceStateDetail
from backend.app.cloud.schema.device.device_chat import CreateDeviceChatParam, GetDeviceChatDetail
from backend.app.cloud.schema.device_usage import DeviceUsageQuotaResult, UpdateDeviceUsageParam
from backend.app.cloud.schema.token import MiniProvisionBindParam, MiniProvisionStatusDetail
from backend.app.cloud.schema.user import DeviceAuthParam
from backend.app.cloud.service.auth_service import auth_service
from backend.app.cloud.service.baby_service import baby_service
from backend.app.cloud.service.device_service import device_service
from backend.app.cloud.service.device_usage_service import device_usage_service
from backend.app.cloud.service.device.gateway import DeviceGateway
from backend.common.pagination import DependsPagination, PageData
from backend.common.response.response_schema import ResponseModel, ResponseSchemaModel, response_base
from backend.common.security.auth import DependsDeviceAuth
from backend.common.security.jwt import DependsJwtAuth
from backend.database.db import CurrentSession, CurrentSessionTransaction
from backend.utils.timezone import timezone

router = APIRouter()


@router.post('/request', summary='通用设备请求', dependencies=[DependsDeviceAuth])
async def request_device(
        obj: DeviceCommandRequest,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseModel:
    """通过统一通道向设备发送 service/action/payload 请求。"""
    mqtt_client = await MQTTDependency.get_manager()
    gateway = DeviceGateway(mqtt_client=mqtt_client, model=auth_ctx.model, did=auth_ctx.did)
    data = await gateway.request(
        service=obj.service,
        action=obj.action,
        payload=obj.payload,
        timeout=obj.timeout,
    )
    return response_base.success(data=data)


@router.post('/turn/chat', summary='保存设备聊天记录')
async def create_device_turn_chat(
        db: CurrentSessionTransaction,
        obj: CreateDeviceChatParam,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseModel:
    await device_service.create_chat(db=db, did=auth_ctx.did, obj=obj)
    return response_base.success()


@router.get('/usage', summary='查询设备每日 AI 使用额度', dependencies=[DependsDeviceAuth])
async def get_device_usage(
        db: CurrentSession,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseSchemaModel[DeviceUsageQuotaResult]:
    usage_date = timezone.now().date()
    usage = await device_usage_service.get_daily_usage(db=db, did=auth_ctx.did, usage_date=usage_date)
    data = device_usage_service.build_quota_result(did=auth_ctx.did, usage_date=usage_date, usage=usage)
    return response_base.success(data=DeviceUsageQuotaResult.model_validate(data))


@router.post('/usage', summary='更新设备每日 AI 使用额度', dependencies=[DependsDeviceAuth])
async def update_device_usage(
        db: CurrentSessionTransaction,
        obj: UpdateDeviceUsageParam,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseSchemaModel[DeviceUsageQuotaResult]:
    usage_date = timezone.now().date()
    await device_usage_service.record_usage(
        db=db, did=auth_ctx.did, event_type=obj.event_type, event_key=obj.event_key,
        asr_seconds=obj.asr_seconds,
        asr_characters=obj.asr_characters,
        tts_characters=obj.tts_characters,
        usage_date=usage_date,
    )
    usage = await device_usage_service.get_daily_usage(db=db, did=auth_ctx.did, usage_date=usage_date)
    data = device_usage_service.build_quota_result(
        did=auth_ctx.did,
        usage_date=usage_date,
        usage=usage,
    )
    return response_base.success(data=DeviceUsageQuotaResult.model_validate(data))


@router.get('/bind/state', summary='设备绑定关系', dependencies=[DependsDeviceAuth])
async def bind_state(
        db: CurrentSession,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseSchemaModel[GetDeviceBindStateDetail]:
    data = await device_service.get_bind_state(db=db, did=auth_ctx.did)
    return response_base.success(data=GetDeviceBindStateDetail.model_validate(data))


@router.post('/bind/token', summary='设备通过配网 token 绑定用户')
async def bind_device_by_token(
        db: CurrentSessionTransaction,
        obj: MiniProvisionBindParam,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseSchemaModel[MiniProvisionStatusDetail]:
    data = await auth_service.bind_device_by_mini_provision_token(
        db=db,
        device=auth_ctx,
        token=obj.token,
    )
    return response_base.success(data=data)


@router.post('/baby/bind', summary='绑定设备宝宝关系', dependencies=[DependsJwtAuth])
async def bind_device_baby(
        request: Request,
        db: CurrentSessionTransaction,
        obj: DeviceBabyParam,
) -> ResponseModel:
    await baby_service.bind_device_baby(db=db, user_id=request.user.id, obj=obj)
    return response_base.success()


@router.post('/baby/unbind', summary='解绑设备宝宝关系', dependencies=[DependsJwtAuth])
async def unbind_device_baby(
        request: Request,
        db: CurrentSessionTransaction,
        obj: DeviceBabyParam,
) -> ResponseModel:
    await baby_service.unbind_device_baby(db=db, user_id=request.user.id, obj=obj)
    return response_base.success()


@router.post('/toys/unlock', summary='设备解锁玩偶', dependencies=[DependsDeviceAuth])
async def unlock_device_toy(
        db: CurrentSessionTransaction,
        obj: DeviceToyUnlockParam,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseModel:
    await device_service.unlock_toy(db=db, did=auth_ctx.did, obj=obj)
    return response_base.success()


@router.get('/{pk}/toys', summary='分页获取设备玩偶列表', dependencies=[DependsJwtAuth, DependsPagination])
async def get_device_toys(
        request: Request,
        db: CurrentSession,
        pk: Annotated[int, Path(description='设备 ID')],
) -> ResponseSchemaModel[PageData[DeviceToyListItem]]:
    page_data = await device_service.get_device_toy_list(db=db, user_id=request.user.id, device_id=pk)
    return response_base.success(data=page_data)


@router.get('/{pk}/chat', summary='分页获取设备聊天记录', dependencies=[DependsJwtAuth, DependsPagination])
async def get_device_chat_paginated(
        db: CurrentSession,
        request: Request,
        pk: Annotated[int, Path(description='设备 ID')],
) -> ResponseSchemaModel[PageData[GetDeviceChatDetail]]:
    page_data = await device_service.get_chat_list(db=db, user_id=request.user.id, device_id=pk)
    return response_base.success(data=page_data)


@router.get('/{pk}', summary='获取设备详情', dependencies=[DependsJwtAuth])
async def get_device(
        request: Request,
        db: CurrentSession,
        pk: Annotated[int, Path(description='设备 ID')],
) -> ResponseSchemaModel[GetDeviceDetail]:
    data = await device_service.get(db=db, user_id=request.user.id, pk=pk)
    return response_base.success(data=data)


@router.get('/{pk}/state', summary='获取设备当前状态', dependencies=[DependsJwtAuth])
async def get_device_state(
        request: Request,
        db: CurrentSession,
        pk: Annotated[int, Path(description='设备 ID')],
) -> ResponseSchemaModel[GetDeviceStateDetail | None]:
    data = await device_service.get_state(db=db, user_id=request.user.id, pk=pk)
    if data is None:
        return response_base.success(data=None)
    return response_base.success(data=GetDeviceStateDetail.model_validate(data))


@router.get('/{pk}/babies', summary='获取设备绑定的宝宝列表', dependencies=[DependsJwtAuth])
async def get_device_babies(
        request: Request,
        db: CurrentSession,
        pk: Annotated[int, Path(description='设备 ID')],
) -> ResponseSchemaModel[list[GetBabyDetail]]:
    data = await baby_service.get_device_babies(db=db, user_id=request.user.id, device_id=pk)
    return response_base.success(data=data)


@router.get('', summary='分页获取设备列表', dependencies=[DependsJwtAuth, DependsPagination])
async def get_device_paginated(
        request: Request,
        db: CurrentSession,
        did: Annotated[str | None, Query(description='设备编码')] = None,
        sn: Annotated[str | None, Query(description='设备序列号')] = None,
        mac: Annotated[str | None, Query(description='MAC地址')] = None,
        model: Annotated[str | None, Query(description='设备型号')] = None,
) -> ResponseSchemaModel[PageData[GetDeviceDetail]]:
    page_data = await device_service.get_list(
        db=db,
        did=did,
        sn=sn,
        mac=mac,
        model=model,
    )
    return response_base.success(data=page_data)


@router.put('/{pk}', summary='更新设备', dependencies=[DependsJwtAuth])
async def update_device(
        request: Request,
        db: CurrentSessionTransaction,
        pk: Annotated[int, Path(description='设备 ID')],
        obj: UpdateDeviceParam,
) -> ResponseModel:
    count = await device_service.update(db=db, user_id=request.user.id, pk=pk, obj=obj)
    if count > 0:
        return response_base.success()
    return response_base.fail()


@router.put('/firmware/update', summary='更新设备固件信息', dependencies=[DependsDeviceAuth])
async def update_device_firmware(
        db: CurrentSessionTransaction,
        obj: UpdateFirmwareParam,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseModel:
    count = await device_service.update_firmware(db=db, did=auth_ctx.did, obj=obj)
    if count > 0:
        return response_base.success()
    return response_base.fail()


@router.delete('/{pk}', summary='删除设备', dependencies=[DependsJwtAuth])
async def delete_device(
        request: Request,
        db: CurrentSession,
        pk: Annotated[int, Path(description='设备 ID')],
) -> ResponseModel:
    device = await device_service.delete(db=db, user_id=request.user.id, pk=pk)
    if device is None:
        return response_base.fail()
    await db.commit()

    # 设备恢复出厂
    mqtt_client = await MQTTDependency.get_manager()
    gateway = DeviceGateway(mqtt_client=mqtt_client, model=device.model, did=device.did)
    await gateway.publish(
        service='system',
        action='factory_reset',
        payload={'target': '', 'value': ''},
    )
    return response_base.success()
