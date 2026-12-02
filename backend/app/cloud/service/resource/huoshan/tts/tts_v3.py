# -*- coding: UTF-8 -*-
"""火山 TTS 3.0 文本转语音服务。"""

import asyncio
import base64
import json
from urllib.parse import quote

import httpx

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam, HuoshanStreamTTSResult
from backend.app.cloud.service.resource.huoshan.config import get_voice_project_for_speaker
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.common.exception import errors
from backend.common.log import log


class TTSV3Service:
    URL = 'https://voice.cn-beijing.volces.com/api/v3/text-to-speech/{speaker}/streaming'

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
            raise errors.ServerError(msg=f'火山 TTS 3.0 项目未配置 API Key：project={project.name}')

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
            name=f'tts-v3:{request_id}',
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
    def _build_voice_settings(
            *, speech_rate: int, loudness_rate: int, pitch: int = 0,
            instructions: list[str] | None = None, dialect_boost: bool = False,
    ) -> dict[str, object]:
        """将百分比调整值转为 V3 倍率，限制在官方支持的 0.5～2.0。"""
        return {
            'speed': round(max(0.5, min(2.0, 1.0 + speech_rate / 100.0)), 3),
            'volume': round(max(0.5, min(2.0, 1.0 + loudness_rate / 100.0)), 3),
            'pitch': pitch,
            'instructions': instructions or [],
            'dialect_boost': dialect_boost,
        }

    @classmethod
    async def _run_stream_task(
            cls,
            *, obj: HuoshanStreamTTSParam, speaker: str, api_key: str, request_id: str,
    ) -> None:
        url = cls.URL.format(speaker=quote(speaker, safe=''))
        payload = {
            'text': obj.text,
            'model_id': 'doubao-seed-tts-3.0',
            'voice_settings': cls._build_voice_settings(
                speech_rate=obj.speech_rate, loudness_rate=obj.loudness_rate,
                pitch=obj.pitch, instructions=obj.instructions, dialect_boost=obj.dialect_boost,
            ),
            'enable_subtitle': False,
            'enable_markdown_filter': obj.enable_markdown_filter,
            'text_normalization': obj.text_normalization,
            'output_format': {'format': 'mp3', 'sample_rate': 24000, 'bit_rate': 64000},
        }
        if obj.language_code is not None:
            payload['language_code'] = obj.language_code
        if obj.pronunciation_dictionary is not None:
            payload['pronunciation_dictionary'] = obj.pronunciation_dictionary.model_dump(exclude_none=True)
        received_audio = False
        completed = False
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                async with client.stream(
                    'POST', url, headers={'X-Api-Key': api_key}, json=payload,
                ) as response:
                    response.raise_for_status()
                    async for raw_line in response.aiter_lines():
                        if not raw_line.strip():
                            continue
                        event = json.loads(raw_line)
                        event_type = event.get('event')
                        if event_type == 'error':
                            raise errors.GatewayError(msg='火山 TTS 3.0 返回语音合成错误')
                        if event_type == 'final':
                            if event.get('reason') != 'TTS_STREAM_FINAL_REASON_CLOSED':
                                raise errors.GatewayError(msg='火山 TTS 3.0 语音合成未正常结束')
                            completed = True
                            break
                        if event_type != 'audio' or not event.get('audio'):
                            continue
                        encoded_audio = event['audio'].strip()
                        if encoded_audio.lower().startswith('data:'):
                            encoded_audio = encoded_audio.split(',', 1)[1]
                        chunk = base64.b64decode(encoded_audio, validate=True)
                        if chunk:
                            received_audio = True
                            await tts_cache.append_audio_delta(chunk, request_id=request_id)
            if not received_audio:
                raise errors.GatewayError(msg='火山 TTS 3.0 未返回音频数据')
            if not completed:
                raise errors.GatewayError(msg='火山 TTS 3.0 音频流意外中断')
        except Exception as exc:
            log.error(f'火山 TTS 3.0 合成任务失败：request_id={request_id}，error={exc}')
        finally:
            await tts_cache.finish_request(request_id=request_id)


tts_v3_service = TTSV3Service()
