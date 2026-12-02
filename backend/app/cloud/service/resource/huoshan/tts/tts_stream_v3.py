# -*- coding: UTF-8 -*-
"""火山 TTS 3.0 WebSocket 双向流合成服务。"""

import asyncio
import base64
import json
import uuid
from collections.abc import AsyncIterator
from urllib.parse import quote

import websockets

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_v3 import TTSV3Service
from backend.common.exception import errors
from backend.common.log import log


class TTSStreamV3Service(TTSV3Service):
    """复用任务提交与缓存，按官方 WebSocket 协议合成完整标签文本。"""

    URL = 'wss://voice.cn-beijing.volces.com/api/v3/text-to-speech/{speaker}/streaming-input'

    @classmethod
    async def stream_audio(
            cls, *, text: str, speaker: str, api_key: str, speech_rate: int = 0, loudness_rate: int = 0,
            language_code: str | None = None, pitch: int = 0, instructions: list[str] | None = None,
            dialect_boost: bool = False, pronunciation_dictionary: dict[str, object] | None = None,
            enable_markdown_filter: bool = False, text_normalization: bool = True,
    ) -> AsyncIterator[bytes]:
        """依次返回音频片段；收到 CLOSED 才完成，错误携带上游排查标识。"""
        url = cls.URL.format(speaker=quote(speaker, safe=''))
        received_audio = False
        async with websockets.connect(
            url,
            additional_headers={'X-Api-Key': api_key, 'X-Request-Id': str(uuid.uuid4())},
            open_timeout=30,
            max_size=10 * 1024 * 1024,
        ) as ws:
            init_payload = {
                'event': 'init',
                'session_id': str(uuid.uuid4()),
                'model_id': 'doubao-seed-tts-3.0',
                'voice_settings': cls._build_voice_settings(
                    speech_rate=speech_rate, loudness_rate=loudness_rate, pitch=pitch,
                    instructions=instructions, dialect_boost=dialect_boost,
                ),
                'language_code': language_code if language_code is not None else 'zh',
                'output_format': {'format': 'mp3', 'sample_rate': 24000, 'bit_rate': 64000},
                'enable_subtitle': False,
                'enable_markdown_filter': enable_markdown_filter,
                'text_normalization': text_normalization,
            }
            if pronunciation_dictionary is not None:
                init_payload['pronunciation_dictionary'] = pronunciation_dictionary
            await ws.send(json.dumps(init_payload, ensure_ascii=False))
            ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
            if ready.get('event') != 'ready':
                raise errors.GatewayError(
                    msg=f'火山 TTS 3.0 WebSocket 初始化失败：{json.dumps(ready, ensure_ascii=False)}',
                )

            # 此入口一次接收完整文本。close 会提交剩余文本，无需 flush 后再提交空批次。
            await ws.send(json.dumps({'event': 'text', 'content': text}, ensure_ascii=False))
            await ws.send(json.dumps({'event': 'close'}))

            while True:
                event = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                event_type = event.get('event')
                if event_type == 'error':
                    raise errors.GatewayError(
                        msg=f'火山 TTS 3.0 WebSocket 合成失败：{json.dumps(event, ensure_ascii=False)}',
                    )
                if event_type == 'audio' and event.get('audio'):
                    encoded_audio = event['audio'].strip()
                    if encoded_audio.lower().startswith('data:'):
                        encoded_audio = encoded_audio.split(',', 1)[1]
                    chunk = base64.b64decode(encoded_audio, validate=True)
                    if chunk:
                        received_audio = True
                        yield chunk
                elif event_type == 'final':
                    reason = event.get('reason')
                    if reason == 'TTS_STREAM_FINAL_REASON_CLOSED':
                        break
                    if reason != 'TTS_STREAM_FINAL_REASON_FLUSHED':
                        raise errors.GatewayError(msg=f'火山 TTS 3.0 WebSocket 结束状态异常：{reason}')

        if not received_audio:
            raise errors.GatewayError(msg='火山 TTS 3.0 WebSocket 未返回音频数据')

    @classmethod
    async def _run_stream_task(
            cls,
            *, obj: HuoshanStreamTTSParam, speaker: str, api_key: str, request_id: str,
    ) -> None:
        try:
            async for chunk in cls.stream_audio(
                text=obj.text, speaker=speaker, api_key=api_key,
                speech_rate=obj.speech_rate, loudness_rate=obj.loudness_rate,
                language_code=obj.language_code,
                pitch=obj.pitch, instructions=obj.instructions, dialect_boost=obj.dialect_boost,
                pronunciation_dictionary=(
                    obj.pronunciation_dictionary.model_dump(exclude_none=True)
                    if obj.pronunciation_dictionary is not None else None
                ),
                enable_markdown_filter=obj.enable_markdown_filter,
                text_normalization=obj.text_normalization,
            ):
                await tts_cache.append_audio_delta(chunk, request_id=request_id)
        except Exception as exc:
            log.error(f'火山 TTS 3.0 双向流合成任务失败：request_id={request_id}，error={exc}')
        finally:
            await tts_cache.finish_request(request_id=request_id)


tts_stream_v3_service = TTSStreamV3Service()
