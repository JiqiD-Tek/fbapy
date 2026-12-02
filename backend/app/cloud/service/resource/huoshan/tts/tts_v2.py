# -*- coding: UTF-8 -*-
"""火山 TTS 2.0 HTTP 单向流合成服务。"""

import asyncio
import base64
import json

import httpx

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam, HuoshanStreamTTSResult
from backend.app.cloud.service.resource.huoshan.config import PUBLIC_VOICE_RESOURCE_ID_V2, get_voice_project_for_speaker
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.common.exception import errors
from backend.common.log import log


class TTSV2Service:
    URL = 'https://openspeech.bytedance.com/api/v3/tts/unidirectional'

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def submit(
            self, obj: HuoshanStreamTTSParam, *, request_id: str | None = None,
    ) -> HuoshanStreamTTSResult:
        """提交合成任务；未指定请求 ID 时创建新的音频缓存。"""
        speaker = obj.speaker.strip()
        if not speaker or not obj.text.strip():
            raise errors.RequestError(msg='说话人 ID 和语音合成文本不能为空')
        project = get_voice_project_for_speaker(speaker)
        if not project.api_key:
            raise errors.ServerError(msg=f'火山 TTS 2.0 项目未配置 API Key：project={project.name}')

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
            self._run_stream_task(obj=obj, speaker=speaker, api_key=project.api_key, request_id=request_id),
            name=f'tts-v2:{request_id}',
        )
        self._tasks[request_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(request_id, None))
        return HuoshanStreamTTSResult(request_id=request_id)

    async def query(self, obj: HuoshanStreamTTSParam, request_id: str) -> HuoshanStreamTTSResult:
        """使用已创建音频缓存的请求 ID 启动合成，立即返回。"""
        return await self.submit(obj, request_id=request_id)

    async def query_and_wait(self, obj: HuoshanStreamTTSParam, request_id: str) -> HuoshanStreamTTSResult:
        """使用已有请求 ID 启动合成，等待任务结束后返回。"""
        result = await self.query(obj, request_id)
        await self._tasks[result.request_id]
        return result

    @staticmethod
    def _build_audio_params(*, speech_rate: int, loudness_rate: int) -> dict[str, str | int]:
        """HTTP 与 WebSocket 共用 V2 音频配置，百分比调整值直接传给上游。"""
        return {
            'format': 'mp3',
            'sample_rate': 24000,
            'speech_rate': speech_rate,
            'loudness_rate': loudness_rate,
        }

    @classmethod
    async def _run_stream_task(
            cls,
            *, obj: HuoshanStreamTTSParam, speaker: str, api_key: str, request_id: str,
    ) -> None:
        headers = {
            'X-Api-Key': api_key,
            'X-Api-Resource-Id': str(obj.resource_id or '').strip() or PUBLIC_VOICE_RESOURCE_ID_V2,
            'X-Control-Require-Usage-Tokens-Return': '*',
        }
        payload = {
            'req_params': {
                'text': obj.text,
                'speaker': speaker,
                'additions': json.dumps({
                    'disable_markdown_filter': False,
                    'disable_emoji_filter': False,
                    'enable_latex_tn': True,
                }),
                'audio_params': {
                    **cls._build_audio_params(speech_rate=obj.speech_rate, loudness_rate=obj.loudness_rate),
                    'enable_subtitle': False,
                },
            },
        }
        received_audio = False
        completed = False
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                async with client.stream(
                    'POST', cls.URL,
                    headers=headers, json=payload,
                ) as response:
                    response.raise_for_status()
                    async for raw_line in response.aiter_lines():
                        if not raw_line.strip():
                            continue
                        event = json.loads(raw_line)
                        code = event.get('code', 0)
                        if code == 20000000:
                            completed = True
                            break
                        if code != 0:
                            raise errors.GatewayError(
                                msg=f'火山 TTS 2.0 合成失败：code={code}，message={event.get("message", "")}',
                            )
                        if not event.get('data'):
                            continue
                        chunk = base64.b64decode(event['data'], validate=True)
                        if chunk:
                            received_audio = True
                            await tts_cache.append_audio_delta(chunk, request_id=request_id)
            if not received_audio:
                raise errors.GatewayError(msg='火山 TTS 2.0 未返回音频数据')
            if not completed:
                raise errors.GatewayError(msg='火山 TTS 2.0 音频流意外中断')
        except Exception as exc:
            log.error(f'火山 TTS 2.0 合成任务失败：request_id={request_id}，error={exc}')
        finally:
            await tts_cache.finish_request(request_id=request_id)


tts_v2_service = TTSV2Service()
