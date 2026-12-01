# -*- coding: UTF-8 -*-
"""火山开放接口和长文本语音合成客户端。"""

from __future__ import annotations

import ast
import asyncio
import json
import uuid

from typing import Any

import httpx

from backend.app.cloud.service.resource.huoshan.exceptions import HuoshanOpenAPIError, HuoshanTTSError
from backend.app.cloud.service.resource.huoshan.models import (
    HUOSHAN_TTS_JSON_CONTENT_TYPE,
    HuoshanLongTextTTSConfig,
    HuoshanOpenAPIConfig,
)

import volcenginesdkcore

from volcenginesdkcore.rest import ApiException as VolcengineApiException
from volcenginesdkspeechsaasprod20250521 import (
    BatchListMegaTTSTrainStatusRequest,
    SPEECHSAASPROD20250521Api,
)


def _get_huoshan_request_id(headers: Any) -> str | None:
    if not headers:
        return None
    return (
        headers.get('X-Tt-logid')
        or headers.get('X-Tt-Logid')
        or headers.get('x-tt-logid')
        or headers.get('X-Api-Request-Id')
        or headers.get('x-api-request-id')
    )


class HuoshanOpenAPIClient:
    LEGACY_SHARED_HOSTS = frozenset({'', 'open.volcengineapi.com'})

    def __init__(self, config: HuoshanOpenAPIConfig) -> None:
        if volcenginesdkcore is None or SPEECHSAASPROD20250521Api is None:
            raise RuntimeError('火山声音管理接口需要安装 volcengine-python-sdk')

        configuration = volcenginesdkcore.Configuration()
        configuration.ak = config.access_key
        configuration.sk = config.secret_key
        configuration.region = config.region
        configuration.client_side_validation = False
        configuration.connect_timeout = config.timeout
        configuration.read_timeout = config.timeout

        host = config.host.strip().removeprefix('https://').removeprefix('http://').rstrip('/')
        if host and host not in self.LEGACY_SHARED_HOSTS:
            configuration.host = host

        self._api = SPEECHSAASPROD20250521Api(volcenginesdkcore.ApiClient(configuration))

    async def close(self) -> None:
        return None

    async def batch_list_mega_tts_train_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = BatchListMegaTTSTrainStatusRequest(
            _configuration=self._api.api_client.configuration,
            **payload,
        )
        return await self._invoke(self._api.batch_list_mega_tts_train_status, request)

    async def _invoke(self, func: Any, request: Any) -> dict[str, Any]:
        try:
            response = await asyncio.to_thread(func, request)
        except VolcengineApiException as exc:
            raise self._convert_sdk_error(exc) from exc
        return self._marshal_response(response)

    @staticmethod
    def _marshal_response(response: Any) -> dict[str, Any]:
        metadata = getattr(response, '_metadata', None)
        response_metadata = metadata.to_dict() if metadata and hasattr(metadata, 'to_dict') else {}
        result = response.to_dict() if hasattr(response, 'to_dict') else response
        return {
            'response_metadata': response_metadata,
            'result': result,
        }

    @classmethod
    def _convert_sdk_error(cls, exc: Exception) -> HuoshanOpenAPIError:
        status_code = int(getattr(exc, 'status', 500) or 500)
        parsed_payload = cls._parse_error_payload(getattr(exc, 'body', None))
        parsed_reason = cls._parse_error_payload(getattr(exc, 'reason', None))
        parsed = parsed_payload or parsed_reason or {}

        if parsed and status_code == 200:
            status_code = 400

        headers = getattr(exc, 'headers', None) or {}
        request_id = parsed.get('RequestId') or parsed.get('request_id') or _get_huoshan_request_id(headers)
        code = parsed.get('Code') or parsed.get('code') or str(status_code)
        message = (
                parsed.get('Message')
                or parsed.get('message')
                or str(getattr(exc, 'reason', None) or exc)
                or '火山开放接口请求失败'
        )
        payload: Any = parsed or getattr(exc, 'body', None) or getattr(exc, 'reason', None)

        return HuoshanOpenAPIError(
            status_code=status_code,
            code=code,
            message=message,
            request_id=request_id,
            payload=payload,
        )

    @staticmethod
    def _parse_error_payload(raw: Any) -> dict[str, Any]:
        if not raw:
            return {}
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return {}
            for parser in (json.loads, ast.literal_eval):
                try:
                    value = parser(text)
                except (ValueError, SyntaxError):
                    continue
                if isinstance(value, dict):
                    return value
        return {}


class HuoshanLongTextTTSClient:
    """火山长文本语音合成客户端。"""

    SUCCESS_CODES = {0, 20000000}
    SUBMIT_URL = 'https://openspeech.bytedance.com/api/v3/tts/submit'
    QUERY_URL = 'https://openspeech.bytedance.com/api/v3/tts/query'

    def __init__(self, config: HuoshanLongTextTTSConfig) -> None:
        self._config: HuoshanLongTextTTSConfig = config
        self._client = httpx.AsyncClient(timeout=config.timeout)

    @property
    def resource_id(self) -> str:
        return self._config.resource_id

    @property
    def query_resource_id(self) -> str:
        return self._config.query_resource_id

    async def close(self) -> None:
        await self._client.aclose()

    async def submit(self, *, payload: dict[str, Any], resource_id: str | None = None) -> dict[str, Any]:
        return await self._request_json(
            url=self.SUBMIT_URL,
            body=payload,
            resource_id=resource_id or self._config.resource_id,
        )

    async def query(self, *, task_id: str, resource_id: str | None = None) -> dict[str, Any]:
        return await self._request_json(
            url=self.QUERY_URL,
            body={'task_id': task_id},
            resource_id=resource_id or self._config.query_resource_id,
        )

    async def download_file(self, *, url: str) -> bytes:
        try:
            response = await self._client.get(url, follow_redirects=True, timeout=self._config.timeout)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise HuoshanTTSError(
                status_code=exc.response.status_code,
                code='DownloadError',
                message=f'火山音频下载失败：HTTP {exc.response.status_code}',
                payload=exc.response.text,
            ) from exc
        except httpx.RequestError as exc:
            raise HuoshanTTSError(
                status_code=502,
                code='DownloadError',
                message=f'火山音频下载失败：{exc}',
            ) from exc
        return response.content

    async def _request_json(self, *, url: str, body: dict[str, Any], resource_id: str) -> dict[str, Any]:
        headers = {
            'Accept': 'application/json',
            'Content-Type': HUOSHAN_TTS_JSON_CONTENT_TYPE,
            'X-Api-App-Id': self._config.app_id,
            'X-Api-Access-Key': self._config.access_key,
            'X-Api-Resource-Id': resource_id,
            'X-Api-Request-Id': uuid.uuid4().hex,
        }
        try:
            response = await self._client.post(url, json=body, headers=headers)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise HuoshanTTSError(
                status_code=504,
                code=type(exc).__name__,
                message=f'火山语音合成请求超时：{type(exc).__name__}：{exc}',
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise HuoshanTTSError(
                status_code=exc.response.status_code,
                code=str(exc.response.status_code),
                message=f'火山语音合成请求失败：HTTP {exc.response.status_code}',
                payload=exc.response.text,
                request_id=_get_huoshan_request_id(exc.response.headers),
            ) from exc
        except httpx.RequestError as exc:
            raise HuoshanTTSError(
                status_code=502,
                code='RequestError',
                message=f'火山语音合成请求失败：{type(exc).__name__}：{exc}',
            ) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise HuoshanTTSError(
                status_code=response.status_code,
                code='InvalidResponse',
                message='火山语音合成返回了非 JSON 响应',
                payload=response.text,
            ) from exc
        code = int((data or {}).get('code', -1))
        if code in self.SUCCESS_CODES:
            request_id = _get_huoshan_request_id(response.headers)
            if isinstance(data, dict) and request_id:
                return {**data, '_request_id': request_id}
            return data
        raise HuoshanTTSError(
            status_code=response.status_code,
            code=str(code),
            message=str((data or {}).get('message') or '火山语音合成返回错误'),
            payload=data,
            request_id=_get_huoshan_request_id(response.headers),
        )

    @staticmethod
    def infer_query_resource_id(resource_id: str) -> str:
        if resource_id in ('seed-tts-1.0', 'seed-tts-2.0'):
            return 'volc.service_type.10029'
        return resource_id


class HuoshanTTSV1Client:
    """火山 TTS 1.0 HTTP 非流式客户端。

    V1 使用 ``Authorization: Bearer;token``，协议与 V3 长文本接口不同，
    因此单独封装传输层，避免把协议差异泄漏到 TTS service。
    """

    URL = 'https://openspeech.bytedance.com/api/v1/tts'

    def __init__(self, *, access_token: str, timeout: float = 60.0) -> None:
        self._access_token = access_token
        self._client = httpx.AsyncClient(timeout=timeout)

    async def __aenter__(self) -> 'HuoshanTTSV1Client':
        return self

    async def __aexit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def synthesize(self, *, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            'Authorization': f'Bearer;{self._access_token}',
            'Content-Type': 'application/json',
        }
        try:
            response = await self._client.post(self.URL, headers=headers, json=payload)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise HuoshanTTSError(
                status_code=504,
                code=type(exc).__name__,
                message=f'火山 TTS 1.0 请求超时：{exc}',
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise HuoshanTTSError(
                status_code=exc.response.status_code,
                code=str(exc.response.status_code),
                message=f'火山 TTS 1.0 请求失败：HTTP {exc.response.status_code}',
                payload=exc.response.text,
                request_id=_get_huoshan_request_id(exc.response.headers),
            ) from exc
        except httpx.RequestError as exc:
            raise HuoshanTTSError(
                status_code=502,
                code='RequestError',
                message=f'火山 TTS 1.0 请求失败：{exc}',
            ) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise HuoshanTTSError(
                status_code=response.status_code,
                code='InvalidResponse',
                message='火山 TTS 1.0 返回了无效 JSON',
                payload=response.text,
                request_id=_get_huoshan_request_id(response.headers),
            ) from exc
        if not isinstance(data, dict):
            raise HuoshanTTSError(
                status_code=response.status_code,
                code='InvalidResponse',
                message='火山 TTS 1.0 返回了非对象 JSON',
                payload=data,
                request_id=_get_huoshan_request_id(response.headers),
            )
        return data
