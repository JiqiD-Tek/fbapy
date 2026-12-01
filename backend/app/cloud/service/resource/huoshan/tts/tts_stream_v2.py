# -*- coding: UTF-8 -*-
"""按照官方 demo 流程实现的 TTS 2.0 WebSocket 双向流合成。"""

import asyncio
import gzip
import json
import uuid
from dataclasses import dataclass
from enum import IntEnum

import websockets
from websockets.asyncio.client import ClientConnection

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.config import PUBLIC_VOICE_RESOURCE_ID_V2
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_v2 import TTSV2Service
from backend.common.exception import errors
from backend.common.log import log


class MsgType(IntEnum):
    FullServerResponse = 9
    AudioOnlyServer = 11
    Error = 15


class EventType(IntEnum):
    StartConnection = 1
    FinishConnection = 2
    ConnectionStarted = 50
    ConnectionFailed = 51
    ConnectionFinished = 52
    StartSession = 100
    FinishSession = 102
    SessionStarted = 150
    SessionFinished = 152
    SessionFailed = 153
    TaskRequest = 200


@dataclass(slots=True)
class Message:
    type: MsgType
    event: int = 0
    payload: bytes = b''


async def _send_event(
        websocket: ClientConnection, event: EventType, payload: bytes = b'{}', session_id: str | None = None,
) -> None:
    message = bytearray([
        0x11,  # 高 4 位：协议版本 1；低 4 位：消息头长度 1，单位为 4 字节。
        0x14,  # 高 4 位：完整客户端请求 1；低 4 位：携带事件标志 4。
        0x10,  # 高 4 位：JSON 序列化 1；低 4 位：不压缩 0。
        0x00,  # 保留字段。
    ])
    message.extend(event.to_bytes(4, 'big', signed=True))
    if session_id is not None:
        encoded_session_id = session_id.encode()
        message.extend(len(encoded_session_id).to_bytes(4, 'big'))
        message.extend(encoded_session_id)
    message.extend(len(payload).to_bytes(4, 'big'))
    message.extend(payload)
    await websocket.send(bytes(message))


async def start_connection(websocket: ClientConnection) -> None:
    await _send_event(websocket, EventType.StartConnection)


async def finish_connection(websocket: ClientConnection) -> None:
    await _send_event(websocket, EventType.FinishConnection)


async def start_session(websocket: ClientConnection, payload: bytes, session_id: str) -> None:
    await _send_event(websocket, EventType.StartSession, payload, session_id)


async def task_request(websocket: ClientConnection, payload: bytes, session_id: str) -> None:
    await _send_event(websocket, EventType.TaskRequest, payload, session_id)


async def finish_session(websocket: ClientConnection, session_id: str) -> None:
    await _send_event(websocket, EventType.FinishSession, session_id=session_id)


def _read_integer(data: bytes, offset: int) -> tuple[int, int]:
    if offset + 4 > len(data):
        raise ValueError('TTS 2.0 协议响应长度不足')
    return int.from_bytes(data[offset:offset + 4], 'big', signed=True), offset + 4


def _read_bytes(data: bytes, offset: int) -> tuple[bytes, int]:
    size, offset = _read_integer(data, offset)
    if size < 0 or offset + size > len(data):
        raise ValueError('TTS 2.0 协议字段长度无效')
    return data[offset:offset + size], offset + size


async def receive_message(websocket: ClientConnection, *, timeout: float = 30.0) -> Message:
    data = await asyncio.wait_for(websocket.recv(), timeout=timeout)
    if not isinstance(data, bytes) or len(data) < 4:
        raise ValueError('TTS 2.0 返回了无效的二进制消息')
    offset = (data[0] & 0x0F) * 4
    if data[0] >> 4 != 1 or offset < 4 or offset > len(data):
        raise ValueError('TTS 2.0 协议消息头无效')
    message = Message(type=MsgType(data[1] >> 4))
    flags = data[1] & 0x0F
    compression = data[2] & 0x0F
    if flags & 1:
        _, offset = _read_integer(data, offset)
    if flags & 4:
        message.event, offset = _read_integer(data, offset)
    error_code = 0
    if message.type == MsgType.Error:
        error_code, offset = _read_integer(data, offset)
    elif flags & 4:
        # 连接级响应携带连接 ID，其他事件携带会话 ID。
        _, offset = _read_bytes(data, offset)
    if offset < len(data):
        message.payload, offset = _read_bytes(data, offset)
    if offset != len(data):
        raise ValueError('TTS 2.0 协议响应存在多余数据')
    if compression == 1:
        message.payload = gzip.decompress(message.payload)
    elif compression != 0:
        raise ValueError('TTS 2.0 返回了不支持的压缩格式')
    if message.type == MsgType.Error or message.event in {EventType.ConnectionFailed, EventType.SessionFailed}:
        detail = message.payload.decode('utf-8', errors='replace')
        raise errors.GatewayError(msg=f'火山 TTS 2.0 双向流返回错误：code={error_code}，detail={detail}')
    return message


async def wait_for_event(
        websocket: ClientConnection, message_type: MsgType, event: EventType, *, timeout: float = 30.0,
) -> Message:
    message = await receive_message(websocket, timeout=timeout)
    if message.type != message_type or message.event != event:
        raise errors.GatewayError(msg=f'火山 TTS 2.0 双向流事件异常：预期 {event.name}，收到 {message.event}')
    return message


class TTSStreamV2Service(TTSV2Service):
    """复用 TTS 2.0 的任务提交和项目配置，使用独立的双向流协议。"""

    URL = 'wss://openspeech.bytedance.com/api/v3/tts/bidirection'

    @classmethod
    async def _run_stream_task(
            cls,
            *, obj: HuoshanStreamTTSParam, speaker: str, api_key: str, request_id: str,
    ) -> None:
        headers = {
            'X-Api-Key': api_key,
            'X-Api-Resource-Id': str(obj.resource_id or '').strip() or PUBLIC_VOICE_RESOURCE_ID_V2,
            'X-Api-Connect-Id': str(uuid.uuid4()),
            'X-Control-Require-Usage-Tokens-Return': '*',
        }
        req_params = {
            'speaker': speaker,
            'audio_params': {
                'format': 'mp3', 'sample_rate': 24000,
                'speech_rate': obj.speech_rate, 'loudness_rate': obj.loudness_rate,
            },
        }
        received_audio = False
        try:
            async with websockets.connect(
                cls.URL,
                additional_headers=headers, max_size=10 * 1024 * 1024, open_timeout=30,
            ) as websocket:
                connection_started = False
                try:
                    await start_connection(websocket)
                    await wait_for_event(websocket, MsgType.FullServerResponse, EventType.ConnectionStarted)
                    connection_started = True

                    session_id = str(uuid.uuid4())
                    await start_session(websocket, json.dumps({
                        'event': EventType.StartSession, 'req_params': req_params,
                    }).encode(), session_id)
                    await wait_for_event(websocket, MsgType.FullServerResponse, EventType.SessionStarted)

                    # HTTP 入口已收到完整文本，一次提交即可，不模拟逐字输入延迟。
                    await task_request(websocket, json.dumps({
                        'event': EventType.TaskRequest, 'req_params': {**req_params, 'text': obj.text},
                    }, ensure_ascii=False).encode(), session_id)
                    await finish_session(websocket, session_id)

                    while True:
                        message = await receive_message(websocket)
                        if message.type == MsgType.AudioOnlyServer:
                            if message.payload:
                                received_audio = True
                                await tts_cache.append_audio_delta(message.payload, request_id=request_id)
                        elif message.type == MsgType.FullServerResponse:
                            if message.event == EventType.SessionFinished:
                                break
                        else:
                            raise errors.GatewayError(msg='火山 TTS 2.0 双向流返回了异常消息')
                finally:
                    if connection_started:
                        try:
                            await finish_connection(websocket)
                            await wait_for_event(
                                websocket, MsgType.FullServerResponse, EventType.ConnectionFinished, timeout=5,
                            )
                        except Exception as exc:
                            log.warning(f'火山 TTS 2.0 双向流结束连接失败：request_id={request_id}，error={exc}')
            if not received_audio:
                raise errors.GatewayError(msg='火山 TTS 2.0 双向流未返回音频数据')
        except Exception as exc:
            log.error(f'火山 TTS 2.0 双向流合成任务失败：request_id={request_id}，error={exc}')
        finally:
            await tts_cache.finish_request(request_id=request_id)


tts_stream_v2_service = TTSStreamV2Service()
