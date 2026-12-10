# -*- coding: UTF-8 -*-
"""火山 TTS 1.0 HTTP 非流式合成服务。"""

import asyncio
import base64
import uuid

import httpx

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam, HuoshanStreamTTSResult
from backend.app.cloud.service.resource.huoshan.config import (
    ICL_RESOURCE_ID_V1,
    TTS_RESOURCE_ID_V1,
    get_voice_project_for_speaker,
)
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.common.exception import errors
from backend.common.log import log


class TTSV1Service:
    """调用旧版 `/api/v1/tts` 接口并把完整音频写入统一缓存。"""

    SUCCESS_CODES = {0, 3000}
    URL = 'https://openspeech.bytedance.com/api/v1/tts'

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def submit(
            self, obj: HuoshanStreamTTSParam, *, request_id: str | None = None,
    ) -> HuoshanStreamTTSResult:
        speaker = obj.speaker.strip()
        if not speaker or not obj.text.strip():
            raise errors.RequestError(msg='说话人 ID 和语音合成文本不能为空')
        project = get_voice_project_for_speaker(speaker)
        if not project.app_id or not project.access_token:
            raise errors.ServerError(msg=f'火山 TTS 1.0 项目未配置访问凭证：project={project.name}')

        resource_id = str(obj.resource_id or '').strip()
        if resource_id and resource_id not in (TTS_RESOURCE_ID_V1, ICL_RESOURCE_ID_V1):
            raise errors.RequestError(msg=f'火山 TTS 1.0 支持的资源 ID 为 {TTS_RESOURCE_ID_V1} 或 {ICL_RESOURCE_ID_V1}')

        if request_id is None:
            request_id = await tts_cache.create_new_request()
        else:
            request_id = request_id.strip()
            if not request_id:
                raise errors.RequestError(msg='request_id 不能为空')

        existing_task = self._tasks.get(request_id)
        if existing_task is not None and not existing_task.done():
            raise errors.ConflictError(msg=f'语音合成任务正在运行，request_id={request_id}')
        task = asyncio.create_task(
            self._run_task(
                obj=obj,
                speaker=speaker,
                app_id=project.app_id,
                access_token=project.access_token,
                request_id=request_id,
            ),
            name=f'tts-v1:{request_id}',
        )
        self._tasks[request_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(request_id, None))
        return HuoshanStreamTTSResult(request_id=request_id)

    async def query(self, obj: HuoshanStreamTTSParam, request_id: str) -> HuoshanStreamTTSResult:
        return await self.submit(obj, request_id=request_id)

    async def query_and_wait(self, obj: HuoshanStreamTTSParam, request_id: str) -> HuoshanStreamTTSResult:
        result = await self.query(obj, request_id)
        task = self._tasks.get(result.request_id)
        if task is not None:
            await task
        return result

    @staticmethod
    def _ratio(value: int, *, minimum: float, maximum: float) -> float:
        """把现有接口的百分比参数转换成 V1 的倍率参数。"""
        return round(max(minimum, min(maximum, 1.0 + int(value) / 100.0)), 3)

    @classmethod
    def _build_payload(
            cls, *, obj: HuoshanStreamTTSParam, speaker: str, app_id: str,
            request_id: str, access_token: str,
    ) -> dict[str, object]:
        return {
            'app': {
                'appid': app_id,
                'token': access_token,
                'cluster': 'volcano_icl' if (obj.resource_id or '').strip() == ICL_RESOURCE_ID_V1 else 'volcano_tts',
            },
            'user': {'uid': request_id},
            'audio': {
                'voice_type': speaker,
                'encoding': 'mp3',
                'rate': 24000,
                'speed_ratio': cls._ratio(obj.speech_rate, minimum=0.1, maximum=2.0),
                'loudness_ratio': cls._ratio(obj.loudness_rate, minimum=0.5, maximum=2.0),
            },
            'request': {
                'reqid': str(uuid.uuid4()),
                'text': obj.text,
                'operation': 'query',
            },
        }

    @classmethod
    async def _run_task(
            cls, *, obj: HuoshanStreamTTSParam, speaker: str, app_id: str,
            access_token: str, request_id: str,
    ) -> None:
        try:
            payload = cls._build_payload(
                obj=obj,
                speaker=speaker,
                app_id=app_id,
                request_id=request_id,
                access_token=access_token,
            )
            headers = {
                'Authorization': f'Bearer;{access_token}',
                'Content-Type': 'application/json',
            }
            async with httpx.AsyncClient(timeout=60.0) as client:
                response = await client.post(cls.URL, headers=headers, json=payload)
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    raise errors.GatewayError(
                        msg=f'火山 TTS 1.0 请求失败：HTTP {response.status_code}，响应={response.text[:500]}',
                    ) from exc
                try:
                    event = response.json()
                except ValueError as exc:
                    raise errors.GatewayError(msg='火山 TTS 1.0 返回了无效 JSON') from exc

            code = int((event or {}).get('code', -1))
            if code not in cls.SUCCESS_CODES:
                raise errors.GatewayError(
                    msg=f'火山 TTS 1.0 合成失败：code={code}，message={(event or {}).get("message", "")}',
                )
            encoded_audio = str((event or {}).get('data') or '').strip()
            if not encoded_audio:
                raise errors.GatewayError(msg='火山 TTS 1.0 未返回音频数据')
            try:
                audio = base64.b64decode(encoded_audio, validate=True)
            except (ValueError, TypeError) as exc:
                raise errors.GatewayError(msg='火山 TTS 1.0 返回了无效音频数据') from exc
            if not audio:
                raise errors.GatewayError(msg='火山 TTS 1.0 未返回音频数据')
            await tts_cache.append_audio_delta(audio, request_id=request_id)
        except Exception as exc:
            log.error(f'火山 TTS 1.0 合成任务失败：request_id={request_id}，error={exc}')
        finally:
            await tts_cache.finish_request(request_id=request_id)


tts_v1_service = TTSV1Service()
