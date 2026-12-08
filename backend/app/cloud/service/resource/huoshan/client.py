# -*- coding: UTF-8 -*-
"""火山声音管理开放接口客户端。"""

from __future__ import annotations

import ast
import asyncio
import json

from dataclasses import dataclass
from typing import Any

import volcenginesdkcore

from volcenginesdkcore.rest import ApiException as VolcengineApiException
from volcenginesdkspeechsaasprod20250521 import (
    BatchListMegaTTSTrainStatusRequest,
    SPEECHSAASPROD20250521Api,
)


@dataclass(frozen=True)
class HuoshanOpenAPIConfig:
    """声音管理客户端的连接和认证配置。"""

    access_key: str
    secret_key: str
    host: str
    region: str
    timeout: float


class HuoshanOpenAPIError(Exception):
    """保留上游 HTTP 状态、业务码和请求标识，交由服务层映射为应用异常。"""

    def __init__(
            self, *, status_code: int, code: str | None, message: str,
            request_id: str | None = None, payload: Any = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.request_id = request_id
        self.payload = payload
        super().__init__(message)

    def __str__(self) -> str:
        detail = f'Huoshan API error [{self.code or "UnknownError"}] {self.message}'
        return f'{detail} (request_id={self.request_id})' if self.request_id else detail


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
