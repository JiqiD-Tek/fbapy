"""验证 TTS 3.0 第一阶段表达和文本控制参数。"""

import asyncio
import base64
import json
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts import tts_stream_v3, tts_v3
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import TTSCache
from backend.common.exception import errors


class MockSocket:
    def __init__(self):
        self.events = deque([
            {'event': 'ready'},
            {'event': 'audio', 'audio': base64.b64encode(b'audio').decode()},
            {'event': 'final', 'reason': 'TTS_STREAM_FINAL_REASON_CLOSED'},
        ])
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def recv(self):
        return json.dumps(self.events.popleft())


def test_v3_options_are_validated_and_serialized():
    obj = HuoshanStreamTTSParam(
        text='测试', speaker='speaker', pitch=3,
        instructions=['自然的四川话'], dialect_boost=True,
        pronunciation_dictionary={'tone': ['重庆/(chong2)(qing4)']},
        enable_markdown_filter=True, text_normalization=False,
    )
    assert tts_v3.TTSV3Service._build_voice_settings(
        speech_rate=0, loudness_rate=0, pitch=obj.pitch,
        instructions=obj.instructions, dialect_boost=obj.dialect_boost,
    ) == {
        'speed': 1.0, 'volume': 1.0, 'pitch': 3,
        'instructions': ['自然的四川话'], 'dialect_boost': True,
    }
    assert obj.pronunciation_dictionary.model_dump() == {'tone': ['重庆/(chong2)(qing4)']}


def test_dialect_boost_requires_instruction():
    with pytest.raises(ValueError, match='instructions'):
        HuoshanStreamTTSParam(text='测试', speaker='speaker', dialect_boost=True)


def test_v3_http_payload_contains_first_phase_options(monkeypatch):
    cache = TTSCache()
    captured = []

    def handler(request):
        captured.append(json.loads(request.content))
        events = [
            {'event': 'audio', 'audio': base64.b64encode(b'audio').decode()},
            {'event': 'final', 'reason': 'TTS_STREAM_FINAL_REASON_CLOSED'},
        ]
        return httpx.Response(200, text='\n'.join(json.dumps(event) for event in events))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(tts_v3.httpx, 'AsyncClient', lambda **kwargs: client)
    monkeypatch.setattr(tts_v3, 'tts_cache', cache)
    obj = HuoshanStreamTTSParam(
        text='测试', speaker='speaker', pitch=2, instructions=['温柔自然'], dialect_boost=True,
        pronunciation_dictionary={'tone': ['AI/人工智能']},
        enable_markdown_filter=True, text_normalization=False,
    )

    async def run():
        request_id = await cache.create_new_request()
        await tts_v3.TTSV3Service._run_stream_task(
            obj=obj, speaker='speaker', api_key='test-key', request_id=request_id,
        )
        assert await cache.get_audio_bytes(request_id=request_id) == b'audio'

    asyncio.run(run())
    payload = captured[0]
    assert payload['voice_settings']['pitch'] == 2
    assert payload['voice_settings']['instructions'] == ['温柔自然']
    assert payload['voice_settings']['dialect_boost'] is True
    assert payload['pronunciation_dictionary'] == {'tone': ['AI/人工智能']}
    assert payload['enable_markdown_filter'] is True
    assert payload['text_normalization'] is False


def test_v3_websocket_init_contains_first_phase_options(monkeypatch):
    socket = MockSocket()
    monkeypatch.setattr(tts_stream_v3.websockets, 'connect', Mock(return_value=socket))

    async def run():
        chunks = [chunk async for chunk in tts_stream_v3.TTSStreamV3Service.stream_audio(
            text='测试', speaker='speaker', api_key='test-key', pitch=2,
            instructions=['温柔自然'], dialect_boost=True,
            pronunciation_dictionary={'tone': ['AI/人工智能']},
            enable_markdown_filter=True, text_normalization=False,
        )]
        assert b''.join(chunks) == b'audio'

    asyncio.run(run())
    init = socket.sent[0]
    assert init['voice_settings']['pitch'] == 2
    assert init['voice_settings']['instructions'] == ['温柔自然']
    assert init['voice_settings']['dialect_boost'] is True
    assert init['pronunciation_dictionary'] == {'tone': ['AI/人工智能']}
    assert init['enable_markdown_filter'] is True
    assert init['text_normalization'] is False


@pytest.mark.parametrize('mode', ['complete', 'interrupted', 'provider_error', 'no_audio'])
def test_complete_audio_synthesis_propagates_failures(monkeypatch, mode):
    cache = TTSCache()

    def handler(request):
        events = [] if mode == 'no_audio' else [
            {'event': 'audio', 'audio': base64.b64encode(b'complete-audio').decode()},
        ]
        if mode == 'provider_error':
            events.append({'event': 'error'})
        elif mode != 'interrupted':
            events.append({'event': 'final', 'reason': 'TTS_STREAM_FINAL_REASON_CLOSED'})
        return httpx.Response(200, text='\n'.join(json.dumps(event) for event in events))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(tts_v3.httpx, 'AsyncClient', lambda **kwargs: client)
    monkeypatch.setattr(tts_v3, 'tts_cache', cache)
    monkeypatch.setattr(tts_v3, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(name='test', api_key='key'))

    async def run():
        service = tts_v3.TTSV3Service()
        obj = HuoshanStreamTTSParam(text='故事', speaker='speaker')
        tokens = []
        create = cache.create_new_request

        async def create_request():
            token = await create()
            tokens.append(token)
            return token

        monkeypatch.setattr(cache, 'create_new_request', create_request)
        if mode == 'complete':
            assert await service.synthesize(obj) == b'complete-audio'
        else:
            with pytest.raises(errors.GatewayError):
                await service.synthesize(obj)
            with pytest.raises(errors.NotFoundError):
                await cache.get_audio_bytes(request_id=tokens[0])
        await asyncio.sleep(0)
        assert service._tasks == {}

    asyncio.run(run())
