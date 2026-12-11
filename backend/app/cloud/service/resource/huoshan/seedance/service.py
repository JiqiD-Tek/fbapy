"""使用方舟 AsyncArk SDK 创建和查询 Seedance 视频生成任务。"""

import asyncio
import json
import re

from typing import Any

import httpx

from arkruntime import AsyncArk
from arkruntime._exceptions import ArkAPIConnectionError, ArkAPIError, ArkAPIStatusError, ArkAPITimeoutError
from pydantic import BaseModel, ValidationError

from backend.app.cloud.service.resource.huoshan.seedance.schemas import (
    SeedanceCreateTaskParam,
    SeedanceCreateTaskResult,
    SeedanceTaskResult,
)
from backend.common.exception import errors
from backend.common.log import log
from backend.core.conf import settings

DEFAULT_BASE_URL = 'https://ark.cn-beijing.volces.com/api/v3'


class SeedanceService:
    """创建任务立即返回 ID；查询返回状态，轮询由调用方控制。"""

    TIMEOUT_SECONDS = 60.0

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def create_task(self, obj: SeedanceCreateTaskParam) -> SeedanceCreateTaskResult:
        """提交一次视频生成请求，不自动重试，避免重复创建和计费。"""
        model = obj.model or settings.SEEDANCE_MODEL.strip()
        if not model:
            raise errors.ServerError(msg='请配置 SEEDANCE_MODEL')
        try:
            obj.validate_model_constraints(model)
        except ValueError as exc:
            raise errors.RequestError(msg=str(exc)) from None
        payload = obj.model_dump(exclude_none=True)
        payload['model'] = model
        if len(json.dumps(payload, ensure_ascii=False).encode('utf-8')) > 64 * 1024 * 1024:
            raise errors.RequestError(msg='Seedance 请求体不能超过 64 MB，请使用素材 URL 或 asset:// 地址')
        body = await self._request(payload=payload)
        try:
            result = SeedanceCreateTaskResult.model_validate({**body, 'model': model})
        except ValidationError:
            raise errors.GatewayError(msg='方舟视频生成服务未返回有效任务 ID') from None
        log.info('Seedance 视频任务已创建：task_id={}，model={}', result.id, model)
        return result

    async def get_task(self, task_id: str) -> SeedanceTaskResult:
        """查询任务快照；failed、expired、cancelled 仍正常返回，保留上游错误信息。"""
        normalized_id = task_id.strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]+', normalized_id):
            raise errors.RequestError(msg='任务 ID 只能包含字母、数字、下划线和连字符')
        body = await self._request(task_id=normalized_id)
        try:
            return SeedanceTaskResult.model_validate(body)
        except ValidationError:
            raise errors.GatewayError(msg='方舟视频生成服务未返回有效任务状态或视频结果') from None

    async def _request(
            self, *, payload: dict[str, Any] | None = None, task_id: str | None = None,
    ) -> dict[str, Any]:
        """集中处理 SDK 连接、超时、响应校验和错误映射。"""
        api_key = settings.DOUBAO_API_KEY.strip()
        if not api_key:
            raise errors.ServerError(msg='请配置 DOUBAO_API_KEY，使用具备 Seedance 模型权限的方舟 API Key')
        request_id: str | None = None

        async def capture_response(response: httpx.Response) -> None:
            nonlocal request_id
            request_id = response.headers.get('x-request-id') or response.headers.get('x-tt-logid')
            await response.aread()

        try:
            async with asyncio.timeout(self.TIMEOUT_SECONDS):
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self.TIMEOUT_SECONDS, connect=15.0), transport=self._transport,
                    event_hooks={'response': [capture_response]},
                ) as http_client:
                    async with AsyncArk(
                        base_url=(settings.DOUBAO_BASE_URL.strip() or DEFAULT_BASE_URL).rstrip('/'),
                        api_key=api_key, max_retries=0, timeout=self.TIMEOUT_SECONDS, http_client=http_client,
                    ) as client:
                        if payload is not None:
                            response = await client.content_generation.tasks.create(**payload)
                        else:
                            response = await client.content_generation.tasks.get(task_id=task_id)
        except (TimeoutError, ArkAPITimeoutError):
            log.warning('Seedance 请求超时：task_id={}，request_id={}', task_id, request_id)
            raise errors.GatewayError(msg='Seedance 视频任务请求超时') from None
        except (ArkAPIConnectionError, httpx.RequestError):
            log.warning('Seedance 网络请求失败：task_id={}，request_id={}', task_id, request_id)
            raise errors.GatewayError(msg='无法连接方舟视频生成服务') from None
        except httpx.HTTPStatusError as exc:
            try:
                body = exc.response.json()
            except ValueError:
                body = {}
            self._raise_upstream_error(exc.response.status_code, body, request_id)
            raise
        except ArkAPIStatusError as exc:
            self._raise_upstream_error(exc.status_code, {'error': exc.body}, request_id or exc.request_id)
            raise
        except ArkAPIError:
            raise errors.GatewayError(msg='方舟视频生成服务响应格式无效') from None

        body = response.model_dump(exclude_none=True) if isinstance(response, BaseModel) else response
        if not isinstance(body, dict):
            raise errors.GatewayError(msg='方舟视频生成服务响应格式无效')
        # 查询失败任务时 error 是任务的结果；无 status 的 error 才是接口调用错误。
        if body.get('error') and not body.get('status'):
            self._raise_upstream_error(200, body, request_id)
        return {**body, 'request_id': request_id or body.get('request_id')}

    @staticmethod
    def _raise_upstream_error(status: int, body: Any, request_id: str | None) -> None:
        detail = body.get('error') if isinstance(body, dict) else None
        if isinstance(detail, dict) and isinstance(detail.get('error'), dict):
            detail = detail['error']
        code = detail.get('code') if isinstance(detail, dict) else None
        data = {'upstream_status': status, 'upstream_code': code, 'request_id': request_id}
        log.warning('Seedance 上游调用失败：status={}，code={}，request_id={}', status, code, request_id)
        if status in (401, 403):
            raise errors.ServerError(msg='方舟 API Key 或 Seedance 模型权限配置异常', data=data)
        if status == 404:
            raise errors.NotFoundError(msg='Seedance 任务或模型不存在，任务也可能已过期', data=data)
        if status == 429:
            raise errors.RequestError(code=429, msg='Seedance 视频请求过于频繁，请稍后重试', data=data)
        if 400 <= status < 500:
            raise errors.RequestError(msg='方舟拒绝视频生成请求，请检查参数与内容', data=data)
        raise errors.GatewayError(msg='方舟视频生成服务调用失败', data=data)


seedance_service = SeedanceService()
