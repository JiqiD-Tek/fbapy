"""从四个业务入口验证语速、音量进入 HTTP 请求和 WebSocket 二进制帧。"""

import asyncio
import base64
import json
import struct
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from backend.app.cloud.api.v1.resource import huoshan as api
from backend.app.cloud.service.resource.huoshan.tts import tts_stream_v1, tts_stream_v2, tts_v1, tts_v2
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import TTSCache


class BinarySocket:
    def __init__(self, responses):
        self.responses = deque(responses)
        self.sent = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.close()

    async def send(self, frame):
        self.sent.append(frame)

    async def recv(self):
        await asyncio.sleep(0)
        return self.responses.popleft()

    async def close(self):
        self.closed = True


def v2_response(event):
    """连接及会话响应：事件、标识、JSON 负载。"""
    return b'\x11\x94\x10\x00' + struct.pack('>iI', event, 4) + b'test' + struct.pack('>I', 2) + b'{}'


@pytest.mark.parametrize('route,service_class,service_module,base_module,resource_id,expected_cluster', [
    ('v1', tts_v1.TTSV1Service, tts_v1, tts_v1, None, 'volcano_tts'),
    ('stream_v1', tts_stream_v1.TTSStreamV1Service, tts_stream_v1, tts_v1, None, 'volcano_tts'),
    ('stream_v1', tts_stream_v1.TTSStreamV1Service, tts_stream_v1, tts_v1, 'seed-icl-1.0', 'volcano_icl'),
    ('v2', tts_v2.TTSV2Service, tts_v2, tts_v2, None, None),
    ('stream_v2', tts_stream_v2.TTSStreamV2Service, tts_stream_v2, tts_v2, None, None),
])
@pytest.mark.parametrize('rates,expected_v1', [
    ({}, {'speed_ratio': 1.0, 'loudness_ratio': 1.0}),
    ({'speech_rate': 25, 'loudness_rate': -20}, {'speed_ratio': 1.25, 'loudness_ratio': 0.8}),
    ({'speech_rate': -50, 'loudness_rate': 100}, {'speed_ratio': 0.5, 'loudness_ratio': 2.0}),
])
def test_rates_reach_upstream_and_audio_is_playable(
        monkeypatch, route, service_class, service_module, base_module, resource_id, expected_cluster, rates, expected_v1,
):
    cache = TTSCache()
    service = service_class()
    payloads = []
    log_error = Mock()
    log_warning = Mock()
    audio = b'test-audio'
    text = 'Hello, world!'
    encoded = base64.b64encode(audio).decode()
    # V1 末包带负序号；V2 音频包不含事件或会话 ID。
    v1_final = b'\x11\xb3\x00\x00' + struct.pack('>iI', -1, len(audio)) + audio
    v2_audio = b'\x11\xb0\x00\x00' + struct.pack('>I', len(audio)) + audio
    socket = BinarySocket([v1_final] if route == 'stream_v1' else [
        v2_response(50), v2_response(150), v2_audio, v2_response(152), v2_response(52),
    ])

    def respond(request):
        assert str(request.url) == service.URL
        payloads.append(json.loads(request.content))
        if route == 'v1':
            return httpx.Response(200, json={'code': 3000, 'data': encoded})
        return httpx.Response(200, text='\n'.join([
            json.dumps({'code': 0, 'data': encoded}), json.dumps({'code': 20000000}),
        ]))

    monkeypatch.setattr(base_module, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(
        app_id='test-app', access_token='test-token', api_key='test-key',
    ))
    monkeypatch.setattr(base_module, 'tts_cache', cache)
    monkeypatch.setattr(service_module, 'tts_cache', cache)
    monkeypatch.setattr(api, 'tts_cache', cache)
    monkeypatch.setattr(api, f'tts_{route}_service', service)
    monkeypatch.setattr(service_module.log, 'error', log_error)
    monkeypatch.setattr(service_module.log, 'warning', log_warning)
    if route == 'stream_v1':
        monkeypatch.setattr(tts_stream_v1.websockets, 'connect', AsyncMock(return_value=socket))
    elif route == 'stream_v2':
        monkeypatch.setattr(tts_stream_v2.websockets, 'connect', Mock(return_value=socket))

    app = FastAPI()
    app.include_router(api.router, prefix='/api/v1/resource/huoshan')
    async_client = httpx.AsyncClient

    async def run():
        if route in {'v1', 'v2'}:
            upstream = async_client(transport=httpx.MockTransport(respond))
            monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: upstream)
        async with async_client(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post(f'/api/v1/resource/huoshan/tts/{route}', json={
                'text': text, 'speaker': 'speaker', 'resource_id': resource_id, **rates,
            })
            assert response.status_code == 200
            request_id = response.json()['data']['request_id']
            playback = await asyncio.wait_for(client.get(
                '/api/v1/resource/huoshan/tts', params={'token': request_id, 'type': 'mp3'},
            ), timeout=2)
            assert playback.status_code == 200
            assert playback.content == audio

    asyncio.run(run())
    log_error.assert_not_called()
    log_warning.assert_not_called()
    if route == 'stream_v1':
        assert socket.closed
        assert len(socket.sent) == 1
        payloads = [json.loads(socket.sent[0][8:])]
    elif route == 'stream_v2':
        assert socket.closed
        assert not socket.responses
        for frame in socket.sent:
            event = int.from_bytes(frame[4:8], 'big')
            if event in {100, 200}:
                session_size = int.from_bytes(frame[8:12], 'big')
                payloads.append(json.loads(frame[16 + session_size:]))
        assert [payload['event'] for payload in payloads] == [100, 200]

    assert len(payloads) == (2 if route == 'stream_v2' else 1)
    for payload in payloads:
        if route in {'v1', 'stream_v1'}:
            assert payload['app']['cluster'] == expected_cluster
            assert payload['audio']['speed_ratio'] == expected_v1['speed_ratio']
            assert payload['audio']['loudness_ratio'] == expected_v1['loudness_ratio']
            assert payload['request']['operation'] == ('query' if route == 'v1' else 'submit')
            assert payload['request']['text'] == text
        else:
            audio_params = payload['req_params']['audio_params']
            assert audio_params['speech_rate'] == rates.get('speech_rate', 0)
            assert audio_params['loudness_rate'] == rates.get('loudness_rate', 0)
            if route == 'v2' or payload['event'] == 200:
                assert payload['req_params']['text'] == text
