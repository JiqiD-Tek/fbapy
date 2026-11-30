"""TTS 2.0 HTTP 单向流的项目凭证、事件解析和原播放接口兼容验证。"""

import asyncio
import base64
import gzip
import json
import struct
from collections import deque
from dataclasses import replace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI

from backend.app.cloud.api.v1.resource import huoshan as api
from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan import config
from backend.app.cloud.service.resource.huoshan.tts import tts_v2
from backend.app.cloud.service.resource.huoshan.tts import tts_stream_v2
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import TTSCache
from backend.common.exception import errors


class EventStream(httpx.AsyncByteStream):
    def __init__(self, events):
        self.data = '\n\n'.join(json.dumps(event) for event in events).encode()
        self.closed = False

    async def __aiter__(self):
        # 将 JSON 行拆成多个网络分块，验证逐行解析。
        for offset in range(0, len(self.data), 17):
            await asyncio.sleep(0)
            yield self.data[offset:offset + 17]

    async def aclose(self):
        self.closed = True


@pytest.fixture
def service(monkeypatch):
    instance = tts_v2.TTSV2Service()
    cache = TTSCache()
    projects = tuple(replace(p, api_key=f'{p.name}-test-key') for p in config.VOICE_PROJECTS)
    monkeypatch.setattr(config, 'VOICE_PROJECTS', projects)
    monkeypatch.setattr(config, '_VOICE_PROJECTS_BY_NAME', {p.name: p for p in projects})
    monkeypatch.setattr(tts_v2, 'tts_cache', cache)
    monkeypatch.setattr(api, 'tts_cache', cache)
    monkeypatch.setattr(api, 'tts_v2_service', instance)
    return instance


def mock_upstream(monkeypatch, events, *, status=200):
    stream = EventStream(events)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, stream=stream)

    client_class = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tts_v2.httpx, 'AsyncClient', lambda **kwargs: client_class(transport=transport, **kwargs))
    return requests, stream


@pytest.mark.parametrize('speaker,project,resource_id', [
    ('zh_female_vv_uranus_bigtts', 'default', None),
    ('S_J6luyDOZ1', 'JS61', 'seed-icl-2.0'),
])
def test_submit_and_play_audio_with_original_endpoint(monkeypatch, service, speaker, project, resource_id):
    client_class = httpx.AsyncClient
    requests, stream = mock_upstream(monkeypatch, [
        {'code': 0, 'data': base64.b64encode(b'first').decode()},
        {'code': 0, 'sentence': '字幕或用量信息'},
        {'code': 0, 'data': base64.b64encode(b'-last').decode()},
        {'code': 20000000},
        {'code': 123, 'message': '结束之后不再处理'},
    ])
    app = FastAPI()
    app.include_router(api.router)

    async def run():
        async with client_class(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/tts/v2', json={
                'text': '你好，语音测试', 'speaker': speaker, 'resource_id': resource_id,
                'speech_rate': -10, 'loudness_rate': 20,
            })
            assert response.status_code == 200
            request_id = response.json()['data']['request_id']
            task = service._tasks[request_id]
            for _ in range(2):
                audio = await client.get('/tts', params={'token': request_id, 'type': 'mp3'})
                assert audio.headers['content-type'] == 'audio/mpeg'
                assert audio.headers['x-request-id'] == request_id
                assert audio.content == b'first-last'
            await task
            await asyncio.sleep(0)
            assert not service._tasks

    asyncio.run(run())
    assert stream.closed
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == 'https://openspeech.bytedance.com/api/v3/tts/unidirectional'
    assert request.method == 'POST'
    assert request.headers['X-Api-Key'] == f'{project}-test-key'
    assert request.headers['X-Api-Resource-Id'] == (resource_id or 'seed-tts-2.0')
    assert request.headers['X-Control-Require-Usage-Tokens-Return'] == '*'
    params = json.loads(request.content)['req_params']
    assert params['text'] == '你好，语音测试'
    assert params['speaker'] == speaker
    assert params['audio_params'] == {
        'format': 'mp3', 'sample_rate': 24000, 'speech_rate': -10, 'loudness_rate': 20, 'enable_subtitle': False,
    }
    assert json.loads(params['additions'])['enable_latex_tn'] is True


@pytest.mark.parametrize('status,events,expected', [
    (401, [], b''),
    (200, [{'code': 123, 'message': '合成失败'}], b''),
    (200, [{'code': 0, 'data': 'invalid-base64'}], b''),
    (200, [{'code': 20000000}], b''),
    (200, [{'code': 0, 'data': base64.b64encode(b'partial').decode()}], b'partial'),
])
def test_failure_ends_audio_stream_and_logs_error(monkeypatch, service, status, events, expected):
    _, stream = mock_upstream(monkeypatch, events, status=status)
    log_error = Mock()
    monkeypatch.setattr(tts_v2.log, 'error', log_error)

    async def run():
        result = await service.submit(HuoshanStreamTTSParam(text='你好', speaker='zh_female_vv_uranus_bigtts'))
        await service._tasks[result.request_id]
        async with tts_v2.tts_cache.stream_audio_generator(result.request_id, timeout=0.1) as audio:
            assert b''.join([chunk async for chunk in audio]) == expected

    asyncio.run(run())
    assert stream.closed
    log_error.assert_called_once()


def test_missing_api_key_is_rejected_before_background_task(monkeypatch, service):
    monkeypatch.setattr(config, 'VOICE_PROJECTS', tuple(replace(p, api_key='') for p in config.VOICE_PROJECTS))
    with pytest.raises(errors.ServerError, match='JS61'):
        asyncio.run(service.submit(HuoshanStreamTTSParam(text='你好', speaker='S_J6luyDOZ1')))
    assert not service._tasks


@pytest.mark.parametrize('text,speaker', [(' ', 'S_J6luyDOZ1'), ('你好', ' ')])
def test_blank_input_is_rejected(service, text, speaker):
    with pytest.raises(errors.RequestError):
        asyncio.run(service.submit(HuoshanStreamTTSParam(text=text, speaker=speaker)))
    assert not service._tasks


def wire_field(value):
    return struct.pack('>I', len(value)) + value


def server_frame(event, session_id='', payload=b'{}', *, audio=False, flags=4, compressed=False):
    message_type = 11 if audio else 9
    header = bytes([0x11, (message_type << 4) | flags, (0 if audio else 0x10) | int(compressed), 0])
    body = b''
    if flags & 1:
        body += struct.pack('>i', -1)
    if flags & 4:
        body += struct.pack('>i', event)
        identity = b'connection-id' if event in (50, 51, 52) else session_id.encode()
        body += wire_field(identity)
    return header + body + wire_field(gzip.compress(payload) if compressed else payload)


class MockSocket:
    def __init__(self, events):
        self.events = deque(events)
        self.sent = []
        self.session_id = ''
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def send(self, frame):
        assert frame[:4] == b'\x11\x14\x10\x00'
        event = struct.unpack('>i', frame[4:8])[0]
        offset = 8
        session_id = ''
        if event in (100, 102, 200):
            size = struct.unpack('>I', frame[offset:offset + 4])[0]
            offset += 4
            session_id = frame[offset:offset + size].decode()
            offset += size
            if event == 100:
                self.session_id = session_id
            assert session_id == self.session_id
        size = struct.unpack('>I', frame[offset:offset + 4])[0]
        payload = frame[offset + 4:]
        assert size == len(payload)
        self.sent.append({'event': event, 'session_id': session_id, 'payload': json.loads(payload)})

    async def recv(self):
        assert self.events, '协议流程不应继续读取额外响应'
        event = self.events.popleft()
        if isinstance(event, Exception):
            raise event
        if isinstance(event, bytes):
            return event
        if isinstance(event, tuple):
            return server_frame(352, self.session_id, event[0], audio=True, flags=event[1])
        expected_request = {50: 1, 51: 1, 150: 100, 153: 100, 152: 102, 52: 2}
        assert self.sent[-1]['event'] == expected_request[event]
        return server_frame(event, self.session_id)


@pytest.fixture
def stream_service(monkeypatch, service):
    instance = tts_stream_v2.TTSStreamV2Service()
    monkeypatch.setattr(tts_stream_v2, 'tts_cache', tts_v2.tts_cache)
    monkeypatch.setattr(api, 'tts_stream_v2_service', instance)
    return instance


@pytest.mark.parametrize('speaker,project', [('zh_female_vv_uranus_bigtts', 'default'), ('S_J6luyDOZ1', 'JS61')])
def test_official_websocket_flow_and_original_playback(monkeypatch, stream_service, speaker, project):
    socket = MockSocket([50, 150, (b'first', 4), (b'-last', 0), 152, 52])
    connect = Mock(return_value=socket)
    monkeypatch.setattr(tts_stream_v2.websockets, 'connect', connect)
    app = FastAPI()
    app.include_router(api.router)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/tts/stream_v2', json={
                'text': '完整文本无需逐字延迟', 'speaker': speaker, 'resource_id': 'seed-tts-2.0',
                'speech_rate': -10, 'loudness_rate': 20,
            })
            assert response.status_code == 200
            request_id = response.json()['data']['request_id']
            await stream_service._tasks[request_id]
            for _ in range(2):
                audio = await client.get('/tts', params={'token': request_id, 'type': 'mp3'})
                assert audio.headers['content-type'] == 'audio/mpeg'
                assert audio.content == b'first-last'
            await asyncio.sleep(0)
            assert not stream_service._tasks

    asyncio.run(run())
    assert socket.closed
    assert [message['event'] for message in socket.sent] == [1, 100, 200, 102, 2]
    assert socket.sent[2]['payload']['req_params']['text'] == '完整文本无需逐字延迟'
    assert socket.sent[1]['payload']['req_params']['audio_params'] == {
        'format': 'mp3', 'sample_rate': 24000, 'speech_rate': -10, 'loudness_rate': 20,
    }
    connect.assert_called_once()
    assert connect.call_args.args[0] == 'wss://openspeech.bytedance.com/api/v3/tts/bidirection'
    headers = connect.call_args.kwargs['additional_headers']
    assert headers['X-Api-Key'] == f'{project}-test-key'
    assert headers['X-Api-Resource-Id'] == 'seed-tts-2.0'
    assert connect.call_args.kwargs['max_size'] == 10 * 1024 * 1024


@pytest.mark.parametrize('events', [
    [51],
    [50, 153, 52],
    [50, 150, 152, 52],
    [50, 150, TimeoutError(), 52],
    [50, 150, b'bad', 52],
    [50, 150, b'\x11\xf0\x10\x00' + struct.pack('>i', 123) + wire_field(b'error'), 52],
])
def test_websocket_errors_finish_connection_and_audio_stream(monkeypatch, stream_service, events):
    socket = MockSocket(events)
    monkeypatch.setattr(tts_stream_v2.websockets, 'connect', Mock(return_value=socket))
    log_error = Mock()
    monkeypatch.setattr(tts_stream_v2.log, 'error', log_error)

    async def run():
        result = await stream_service.submit(HuoshanStreamTTSParam(text='你好', speaker='S_J6luyDOZ1'))
        await stream_service._tasks[result.request_id]
        async with tts_v2.tts_cache.stream_audio_generator(result.request_id, timeout=0.1) as audio:
            assert [chunk async for chunk in audio] == []

    asyncio.run(run())
    assert socket.closed
    assert not socket.events
    log_error.assert_called_once()


@pytest.mark.parametrize('flags', [0, 1, 3, 4, 5])
def test_protocol_receives_sequenced_compressed_and_uncompressed_audio(flags):
    payload = b'raw-audio'

    async def run():
        for compressed in (False, True):
            socket = MockSocket([server_frame(352, 'session', payload, audio=True, flags=flags, compressed=compressed)])
            message = await tts_stream_v2.receive_message(socket)
            assert message.type == tts_stream_v2.MsgType.AudioOnlyServer
            assert message.payload == payload

    asyncio.run(run())
