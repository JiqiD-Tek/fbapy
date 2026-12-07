from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response

from backend.app.cloud.schema.quota import (
    DeviceUsageQuotaResult,
    QuotaChangeDetail,
    UpdateDeviceUsageParam,
    UserQuotaDetail,
)
from backend.app.cloud.schema.user import DeviceAuthParam
from backend.app.cloud.service.quota_service import quota_service
from backend.common.pagination import DependsPagination, PageData
from backend.common.response.response_schema import ResponseSchemaModel, response_base
from backend.common.security.auth import DependsDeviceAuth
from backend.common.security.jwt import DependsTerminalAuth
from backend.database.db import CurrentSession, CurrentSessionTransaction

router = APIRouter()


@router.get('/me', summary='查询当前用户额度', dependencies=[DependsTerminalAuth])
async def get_my_quota(
        request: Request,
        db: CurrentSessionTransaction,
) -> ResponseSchemaModel[UserQuotaDetail]:
    """返回登录用户的额度，缺少账户时同时完成首次开户。"""
    data = await quota_service.get_user_quota(db, request.user.id)
    return response_base.success(data=data)


@router.get('/changes', summary='查询额度使用流水', dependencies=[DependsTerminalAuth, DependsPagination])
async def get_quota_changes(
        request: Request,
        db: CurrentSession,
        change_type: str | None = Query(None, max_length=16),
) -> ResponseSchemaModel[PageData[QuotaChangeDetail]]:
    """查询当前用户的额度变更，可按充值、赠送、消费等类型筛选。"""
    page = await quota_service.list_changes(db, request.user.id, change_types=[change_type] if change_type else None)
    return response_base.success(data=page)


@router.get('/usage', summary='查询我的额度使用记录', dependencies=[DependsTerminalAuth, DependsPagination])
async def get_usage_records(
        request: Request,
        db: CurrentSession
) -> ResponseSchemaModel[PageData[QuotaChangeDetail]]:
    """只查询当前用户的 CHAT 和 STORY 消费流水。"""
    page = await quota_service.list_changes(db, request.user.id, change_types=['CHAT', 'STORY'])
    return response_base.success(data=page)


@router.get('/device', summary='申请设备使用额度')
async def get_device_quota(
        db: CurrentSessionTransaction,
        response: Response,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseSchemaModel[DeviceUsageQuotaResult]:
    """查询当前计费用户，首次访问时可能在事务内开通额度账户。"""
    response.headers['Cache-Control'] = 'no-store'
    data = await quota_service.get_device_quota(db, auth_ctx.did)
    return response_base.success(data=data)


@router.post('/device/usage', summary='结算设备用量并保存本轮聊天记录')
async def update_device_quota(
        db: CurrentSession,
        obj: UpdateDeviceUsageParam,
        auth_ctx: DeviceAuthParam = DependsDeviceAuth,
) -> ResponseSchemaModel[DeviceUsageQuotaResult]:
    """由服务层先提交扣费，再补写聊天；设备重试必须沿用原事件标识。"""
    data = await quota_service.settle_device_usage(db, auth_ctx.did, obj)
    return response_base.success(data=data)
