# -*- coding: UTF-8 -*-
"""火山 TTS 3.0 WebSocket 双向流合成服务。"""

import asyncio
import base64
import json
import uuid
from urllib.parse import quote

import websockets

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_v3 import TTSV3Service
from backend.common.exception import errors
from backend.common.log import log


class TTSStreamV3Service(TTSV3Service):
    """复用 TTS 3.0 的提交、项目凭证和缓存，只替换上游合成协议。"""

    URL = 'wss://voice.cn-beijing.volces.com/api/v3/text-to-speech/{speaker}/streaming-input'

    @classmethod
    async def _run_stream_task(
            cls,
            *, obj: HuoshanStreamTTSParam, speaker: str, api_key: str, request_id: str,
    ) -> None:
        url = cls.URL.format(speaker=quote(speaker, safe=''))
        received_audio = False
        try:
            async with websockets.connect(
                url,
                additional_headers={'X-Api-Key': api_key, 'X-Request-Id': str(uuid.uuid4())},
                open_timeout=30,
            ) as ws:
                await ws.send(json.dumps({
                    'event': 'init',
                    'session_id': str(uuid.uuid4()),
                    'model_id': 'doubao-seed-tts-3.0',
                    'language_code': 'zh',
                    'output_format': {'format': 'mp3', 'sample_rate': 24000, 'bit_rate': 64000},
                    'enable_subtitle': False,
                }))
                ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                if ready.get('event') != 'ready':
                    raise errors.GatewayError(msg='火山 TTS 3.0 双向流会话未就绪')

                # 完整保留情绪、语气和非语言标签，由上游解析。
                await ws.send(json.dumps({'event': 'text', 'content': obj.text}, ensure_ascii=False))
                await ws.send(json.dumps({'event': 'flush'}))

                close_sent = False
                while True:
                    event = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                    event_type = event.get('event')
                    if event_type == 'error':
                        raise errors.GatewayError(msg='火山 TTS 3.0 双向流返回语音合成错误')
                    if event_type == 'audio' and event.get('audio'):
                        encoded_audio = event['audio'].strip()
                        if encoded_audio.lower().startswith('data:'):
                            encoded_audio = encoded_audio.split(',', 1)[1]
                        chunk = base64.b64decode(encoded_audio, validate=True)
                        if chunk:
                            received_audio = True
                            await tts_cache.append_audio_delta(chunk, request_id=request_id)
                    elif event_type == 'final':
                        reason = event.get('reason')
                        if reason == 'TTS_STREAM_FINAL_REASON_CLOSED':
                            break
                        if reason == 'TTS_STREAM_FINAL_REASON_FLUSHED':
                            if not close_sent:
                                await ws.send(json.dumps({'event': 'close'}))
                                close_sent = True
                        else:
                            raise errors.GatewayError(msg='火山 TTS 3.0 双向流语音合成未正常结束')

            if not received_audio:
                raise errors.GatewayError(msg='火山 TTS 3.0 双向流未返回音频数据')
        except Exception as exc:
            log.error(f'火山 TTS 3.0 双向流合成任务失败：request_id={request_id}，error={exc}')
        finally:
            await tts_cache.finish_request(request_id=request_id)


tts_stream_v3_service = TTSStreamV3Service()
