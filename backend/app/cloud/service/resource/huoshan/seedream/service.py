"""异步调用方舟 Seedream 图片生成接口。"""

import asyncio

from typing import Any

import httpx

from arkruntime import AsyncArk
from arkruntime._exceptions import ArkAPIConnectionError, ArkAPIError, ArkAPIStatusError, ArkAPITimeoutError
from pydantic import BaseModel, ValidationError

from backend.app.cloud.service.resource.huoshan.seedream.schemas import (
    SeedreamImageToImageParam,
    SeedreamResult,
    SeedreamTextToImageParam,
)
from backend.common.exception import errors
from backend.core.conf import settings


class SeedreamService:
    TIMEOUT_SECONDS = 180.0

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def text_to_image(self, obj: SeedreamTextToImageParam) -> SeedreamResult:
        """不传 image，基于提示词生成图片。"""
        return await self._generate(obj)

    async def image_to_image(self, obj: SeedreamImageToImageParam) -> SeedreamResult:
        """基于一张或多张参考图生成、融合或编辑图片。"""
        return await self._generate(obj)

    async def _generate(self, obj: SeedreamTextToImageParam) -> SeedreamResult:  # ruff: ignore[complex-structure]
        api_key = settings.DOUBAO_API_KEY.strip()
        if not api_key:
            raise errors.ServerError(msg='请配置 DOUBAO_API_KEY，使用具备 Seedream 模型权限的方舟 API Key')
        base_url = settings.DOUBAO_BASE_URL.strip().rstrip('/')
        model = obj.model or settings.SEEDREAM_MODEL.strip()
        if not model:
            raise errors.ServerError(msg='请配置 SEEDREAM_MODEL')
        payload = obj.model_dump(exclude_none=True)
        payload['model'] = model
        timeout = self.TIMEOUT_SECONDS
        request_id: str | None = None

        async def capture_response(response: httpx.Response) -> None:
            nonlocal request_id
            request_id = response.headers.get('x-request-id') or response.headers.get('x-tt-logid')
            await response.aread()

        try:
            # 不自动重试生成请求，避免重复生成与计费。
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(
                        timeout=httpx.Timeout(timeout, connect=15.0),
                        transport=self._transport,
                        event_hooks={'response': [capture_response]},
                ) as http_client:
                    async with AsyncArk(
                            base_url=base_url,
                            api_key=api_key,
                            max_retries=0,
                            timeout=timeout,
                            http_client=http_client,
                    ) as client:
                        generated = await client.images.generate(**payload)
        except (TimeoutError, ArkAPITimeoutError):
            raise errors.GatewayError(msg='Seedream 图片生成超时') from None
        except ArkAPIConnectionError:
            raise errors.GatewayError(msg='无法连接方舟图片生成服务') from None
        except httpx.HTTPStatusError as exc:
            # arkruntime 0.28 may expose raw HTTP errors for invalid requests.
            body: dict[str, Any] = {}
            try:
                body = exc.response.json()
            except ValueError:
                pass
            self._raise_upstream_error(exc.response.status_code, body, request_id)
            raise
        except ArkAPIStatusError as exc:
            self._raise_upstream_error(exc.status_code, {'error': exc.body}, request_id or exc.request_id)
            raise
        except ArkAPIError:
            raise errors.GatewayError(msg='方舟图片生成服务响应格式无效') from None

        if not isinstance(generated, BaseModel):
            raise errors.GatewayError(msg='方舟图片生成服务响应格式无效')
        body = generated.model_dump(exclude_none=True)
        return self._parse_result(body, model=model, request_id=request_id)

    @staticmethod
    def _parse_result(body: dict[str, Any], *, model: str, request_id: str | None) -> SeedreamResult:
        if body.get('error'):
            SeedreamService._raise_upstream_error(200, body, request_id)
        try:
            result = SeedreamResult.model_validate({
                **body,
                'model': body.get('model') or model,
                'request_id': request_id or body.get('request_id'),
            })
        except ValidationError:
            raise errors.GatewayError(
                msg='方舟图片生成服务未返回有效图片结果', data={'request_id': request_id}
            ) from None
        if all(item.error is not None for item in result.data):
            raise errors.GatewayError(msg='Seedream 未能生成图片', data={'request_id': result.request_id})
        return result

    @staticmethod
    def _raise_upstream_error(status: int, body: dict[str, Any], request_id: str | None) -> None:
        detail = body.get('error') if isinstance(body, dict) else None
        if isinstance(detail, dict) and isinstance(detail.get('error'), dict):
            detail = detail['error']
        code = detail.get('code') if isinstance(detail, dict) else None
        data = {'upstream_status': status, 'upstream_code': code, 'request_id': request_id}
        if code == 'InputImageSensitiveContentDetected':
            raise errors.RequestError(msg='参考图未通过方舟内容审核，请使用其他参考图', data=data)
        if status in (401, 403):
            raise errors.ServerError(msg='方舟 API Key 或 Seedream 模型权限配置异常', data=data)
        if status == 429:
            raise errors.RequestError(code=429, msg='Seedream 图片生成请求过于频繁，请稍后重试', data=data)
        if 400 <= status < 500:
            raise errors.RequestError(msg='方舟拒绝图片生成请求，请检查参数与内容', data=data)
        raise errors.GatewayError(msg='方舟图片生成服务调用失败', data=data)


seedream_service = SeedreamService()
