# -*- coding: UTF-8 -*-
"""火山 TTS 1.0 WebSocket 单向流合成服务。"""

from __future__ import annotations

import base64
import json
import struct
import uuid
from typing import Any

import websockets

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_v1 import TTSV1Service
from backend.common.exception import errors
from backend.common.log import log


PROTOCOL_VERSION = 1
HEADER_SIZE = 1
FULL_CLIENT_REQUEST = 1
AUDIO_ONLY_RESPONSE = 11
FULL_SERVER_RESPONSE = 9
ERROR_INFORMATION = 15
FLAG_SEQUENCE = 1
FLAG_NEGATIVE_SEQUENCE = 2
SERIAL_JSON = 1
COMPRESSION_NONE = 0


def _header(message_type: int, flags: int = 0) -> bytes:
    return bytes([
        (PROTOCOL_VERSION << 4) | HEADER_SIZE,
        (message_type << 4) | flags,
        (SERIAL_JSON << 4) | COMPRESSION_NONE,
        0,
    ])


def _request_frame(payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    return _header(FULL_CLIENT_REQUEST) + struct.pack('>I', len(body)) + body


def _read_frame(frame: bytes) -> tuple[int, int, bytes, int | None]:
    if len(frame) < 4:
        raise ValueError('火山 TTS 1.0 WebSocket 响应头不完整')
    message_type = frame[1] >> 4
    flags = frame[1] & 0x0F
    offset = 4
    sequence: int | None = None
    if message_type == ERROR_INFORMATION:
        if len(frame) < offset + 4:
            raise ValueError('火山 TTS 1.0 WebSocket 错误响应不完整')
        sequence = struct.unpack('>i', frame[offset:offset + 4])[0]
        offset += 4
    elif flags & FLAG_SEQUENCE:
        if len(frame) < offset + 4:
            raise ValueError('火山 TTS 1.0 WebSocket 序号不完整')
        sequence = struct.unpack('>i', frame[offset:offset + 4])[0]
        offset += 4
    if len(frame) < offset + 4:
        raise ValueError('火山 TTS 1.0 WebSocket 音频长度不完整')
    size = struct.unpack('>I', frame[offset:offset + 4])[0]
    offset += 4
    if len(frame) < offset + size:
        raise ValueError('火山 TTS 1.0 WebSocket 音频数据不完整')
    return message_type, flags, frame[offset:offset + size], sequence


class TTSStreamV1Service(TTSV1Service):
    """复用 V1 的项目凭证和请求校验，改用 WebSocket 流式返回音频。"""

    URL = 'wss://openspeech.bytedance.com/api/v1/tts/ws_binary'

    @classmethod
    async def _run_task(
            cls,
            *, obj: HuoshanStreamTTSParam, speaker: str, app_id: str,
            access_token: str, request_id: str,
    ) -> None:
        websocket: Any | None = None
        try:
            payload = cls._build_payload(
                obj=obj,
                speaker=speaker,
                app_id=app_id,
                request_id=request_id,
                access_token=access_token,
            )
            payload['request']['operation'] = 'submit'
            payload['request']['reqid'] = str(uuid.uuid4())
            websocket = await websockets.connect(
                cls.URL,
                additional_headers={'Authorization': f'Bearer;{access_token}'},
                max_size=10 * 1024 * 1024,
            )
            await websocket.send(_request_frame(payload))
            while True:
                message_type, _, body, sequence = _read_frame(await websocket.recv())
                if message_type == ERROR_INFORMATION:
                    raise errors.GatewayError(msg=f'火山 TTS 1.0 WebSocket 返回错误：{body.decode("utf-8", "ignore")}')
                if message_type == FULL_SERVER_RESPONSE:
                    if body:
                        event = json.loads(body)
                        if int(event.get('code', 0)) not in (0, 3000):
                            raise errors.GatewayError(msg=f'火山 TTS 1.0 WebSocket 合成失败：{event}')
                    if sequence is None or sequence < 0:
                        break
                    continue
                if message_type != AUDIO_ONLY_RESPONSE:
                    continue
                if body:
                    await tts_cache.append_audio_delta(body, request_id=request_id)
                if sequence is not None and sequence < 0:
                    break
        except Exception as exc:
            log.error(f'火山 TTS 1.0 WebSocket 合成任务失败：request_id={request_id}，error={exc}')
        finally:
            await tts_cache.finish_request(request_id=request_id)
            if websocket is not None:
                try:
                    await websocket.close()
                except Exception as exc:
                    log.error(f'火山 TTS 1.0 WebSocket 关闭失败：request_id={request_id}，error={exc}')


tts_stream_v1_service = TTSStreamV1Service()
