"""旧版长文本 TTS 的真实 HTTP 请求结构和失败路径。"""

import asyncio
import json

from types import SimpleNamespace

import httpx
import pytest

from fastapi import FastAPI

from backend.app.cloud.api.v1.resource import huoshan as api
from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts import tts_v0
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import TTSCache
from backend.common.exception import errors


@pytest.mark.parametrize(('speaker', 'resource_id', 'submit_resource', 'query_resource'), [
    ('S_xKcK2x2X1', None, 'seed-icl-2.0', 'seed-icl-2.0'),
    ('S_xKcK2x2X1', 'seed-icl-1.0', 'seed-icl-1.0', 'seed-icl-1.0'),
    ('S_xKcK2x2X1', '  ', 'seed-icl-2.0', 'seed-icl-2.0'),
    ('zh_male_tiancaitongsheng_uranus_bigtts', None, 'seed-tts-2.0', 'volc.service_type.10029'),
])
def test_synthesis_submits_polls_and_downloads_without_credentials(
        monkeypatch, speaker, resource_id, submit_resource, query_resource,
):
    requests = []
    statuses = iter([0, 1, 2])

    def respond(request):
        requests.append(request)
        if str(request.url) == tts_v0.TTSV0Service.SUBMIT_URL:
            return httpx.Response(200, json={'code': 0, 'data': {'task_id': 'provider-task'}})
        if str(request.url) == tts_v0.TTSV0Service.QUERY_URL:
            return httpx.Response(200, json={'code': 20000000, 'data': {
                'task_status': next(statuses), 'audio_url': 'https://audio.example.com/result.mp3',
            }})
        return httpx.Response(200, content=b'complete-mp3')

    original_client = httpx.AsyncClient
    monkeypatch.setattr(tts_v0.httpx, 'AsyncClient', lambda **kwargs: original_client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))
    selected_speakers = []

    def get_project(value):
        selected_speakers.append(value)
        return SimpleNamespace(name='voice-project', app_id='app-id', access_token='voice-token')

    monkeypatch.setattr(tts_v0, 'get_voice_project_for_speaker', get_project)
    service = tts_v0.TTSV0Service()
    service.QUERY_INTERVAL_SECONDS = 0
    audio = asyncio.run(service.synthesize(HuoshanStreamTTSParam(
        speaker=speaker, text='第一行\r\n第二行', resource_id=resource_id, speech_rate=25, loudness_rate=-20,
    )))
    assert audio == b'complete-mp3'
    assert selected_speakers == [speaker]
    assert len(requests) == 5
    payload = json.loads(requests[0].content)
    assert payload['namespace'] == 'BidirectionalTTS'
    assert payload['req_params']['text'] == '第一行 第二行'
    assert payload['req_params']['speaker'] == speaker
    assert payload['req_params']['audio_params']['speech_rate'] == 25
    assert payload['req_params']['audio_params']['loudness_rate'] == -20
    assert requests[0].headers['X-Api-Resource-Id'] == submit_resource
    for request in requests[1:-1]:
        assert request.headers['X-Api-Resource-Id'] == query_resource
        assert json.loads(request.content) == {'task_id': 'provider-task'}
    assert len({request.headers['X-Api-Request-Id'] for request in requests[:-1]}) == 4
    for request in requests[:-1]:
        assert request.headers['X-Api-App-Id'] == 'app-id'
        assert request.headers['X-Api-Access-Key'] == 'voice-token'
    assert 'X-Api-Access-Key' not in requests[-1].headers
    assert 'X-Api-App-Id' not in requests[-1].headers


@pytest.mark.parametrize('failure', [
    'submit_error', 'no_task', 'query_error', 'failed', 'unknown_status', 'no_url',
    'empty_audio', 'http_error', 'invalid_json', 'invalid_data', 'timeout',
])
def test_synthesis_failure_raises_without_returning_audio(monkeypatch, failure):
    def respond(request):
        if str(request.url) == tts_v0.TTSV0Service.SUBMIT_URL:
            if failure == 'submit_error':
                return httpx.Response(200, json={'code': 123, 'message': 'submit rejected'})
            if failure == 'no_task':
                return httpx.Response(200, json={'code': 0, 'data': {}})
            if failure == 'http_error':
                return httpx.Response(500)
            if failure == 'invalid_json':
                return httpx.Response(200, text='invalid')
            if failure == 'invalid_data':
                return httpx.Response(200, json={'code': 0, 'data': []})
            return httpx.Response(200, json={'code': 0, 'data': {'task_id': 'provider-task'}})
        if str(request.url) == tts_v0.TTSV0Service.QUERY_URL:
            if failure == 'query_error':
                return httpx.Response(200, json={'code': 456, 'message': 'query rejected'})
            status = {'failed': 3, 'unknown_status': None, 'timeout': 1}.get(failure, 2)
            return httpx.Response(200, json={'code': 0, 'data': {
                'task_status': status,
                'audio_url': '' if failure == 'no_url' else 'https://audio.example.com/result.mp3',
            }})
        return httpx.Response(200, content=b'')

    original_client = httpx.AsyncClient
    monkeypatch.setattr(tts_v0.httpx, 'AsyncClient', lambda **kwargs: original_client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))
    monkeypatch.setattr(tts_v0, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(
        name='project', app_id='id', access_token='token',
    ))
    service = tts_v0.TTSV0Service()
    if failure == 'timeout':
        service.SYNTHESIS_TIMEOUT_SECONDS = 0.01
        service.QUERY_INTERVAL_SECONDS = 1
    with pytest.raises(errors.GatewayError) as caught:
        asyncio.run(service.synthesize(HuoshanStreamTTSParam(speaker='speaker', text='台词')))
    if failure == 'timeout':
        assert '超时' in caught.value.msg


@pytest.mark.parametrize('method', ['synthesize', 'submit'])
def test_missing_credentials_fail_before_http_request(monkeypatch, method):
    monkeypatch.setattr(tts_v0, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(
        name='project', app_id='', access_token='',
    ))
    with pytest.raises(errors.ServerError):
        asyncio.run(getattr(tts_v0.TTSV0Service(), method)(HuoshanStreamTTSParam(speaker='speaker', text='台词')))


def test_v0_api_returns_before_synthesis_and_plays_complete_audio(monkeypatch):
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        cache = TTSCache()
        service = tts_v0.TTSV0Service()
        monkeypatch.setattr(tts_v0, 'tts_cache', cache)
        monkeypatch.setattr(api, 'tts_cache', cache)
        monkeypatch.setattr(api, 'tts_v0_service', service)
        monkeypatch.setattr(tts_v0, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(
            name='project', app_id='app-id', access_token='token',
        ))
        requests = []

        async def respond(request):
            requests.append(request)
            if str(request.url) == service.SUBMIT_URL:
                started.set()
                await release.wait()
                return httpx.Response(200, json={'code': 0, 'data': {'task_id': 'provider-task'}})
            if str(request.url) == service.QUERY_URL:
                return httpx.Response(200, json={'code': 0, 'data': {
                    'task_status': 2, 'audio_url': 'https://audio.example.com/result.mp3',
                }})
            return httpx.Response(200, content=b'complete-mp3')

        original_client = httpx.AsyncClient
        monkeypatch.setattr(tts_v0.httpx, 'AsyncClient', lambda **kwargs: original_client(
            transport=httpx.MockTransport(respond), **kwargs,
        ))
        app = FastAPI()
        app.include_router(api.router, prefix='/api/v1/resource/huoshan')
        async with original_client(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await asyncio.wait_for(client.post('/api/v1/resource/huoshan/tts/v0', json={
                'speaker': 'S_xKcK2x2X1', 'text': '孙悟空的台词', 'speech_rate': 25, 'loudness_rate': -20,
            }), timeout=2)
            request_id = response.raise_for_status().json()['data']['request_id']
            assert request_id.startswith('tts_')
            await asyncio.wait_for(started.wait(), timeout=2)
            task = service._tasks[request_id]
            assert not task.done()
            playback = asyncio.create_task(client.get(
                '/api/v1/resource/huoshan/tts', params={'token': request_id},
            ))
            release.set()
            audio_response = await asyncio.wait_for(playback, timeout=2)
            assert audio_response.status_code == 200
            assert audio_response.headers['content-type'] == 'audio/mpeg'
            assert audio_response.content == b'complete-mp3'
            assert cache.is_finished(request_id)
            assert await cache.get_audio_bytes(request_id=request_id) == b'complete-mp3'
            await task
            await asyncio.sleep(0)
            assert request_id not in service._tasks
            payload = json.loads(requests[0].content)
            assert payload['req_params']['speaker'] == 'S_xKcK2x2X1'
            assert payload['req_params']['audio_params']['speech_rate'] == 25
            assert payload['req_params']['audio_params']['loudness_rate'] == -20
            assert (await client.post('/api/v1/resource/huoshan/tts/v0', json={'text': '缺少音色'})).status_code == 422

    asyncio.run(run())


@pytest.mark.parametrize('cancelled', [False, True])
def test_failed_background_task_discards_cache_and_wakes_reader(monkeypatch, cancelled):
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        cache = TTSCache()
        service = tts_v0.TTSV0Service()
        monkeypatch.setattr(tts_v0, 'tts_cache', cache)
        monkeypatch.setattr(tts_v0, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(
            name='project', app_id='app-id', access_token='token',
        ))

        async def synthesize(obj):
            started.set()
            await release.wait()
            raise errors.GatewayError(msg='上游合成失败')

        monkeypatch.setattr(service, 'synthesize', synthesize)
        result = await service.submit(HuoshanStreamTTSParam(speaker='speaker', text='台词'))
        await asyncio.wait_for(started.wait(), timeout=2)
        task = service._tasks[result.request_id]
        async with cache.stream_audio_generator(result.request_id) as stream:
            reader = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            if cancelled:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                release.set()
                await asyncio.wait_for(task, timeout=2)
            with pytest.raises(errors.GatewayError):
                await asyncio.wait_for(reader, timeout=2)
        assert not cache.is_finished(result.request_id)
        with pytest.raises(errors.NotFoundError):
            await cache.get_audio_bytes(request_id=result.request_id)
        await asyncio.sleep(0)
        assert result.request_id not in service._tasks

    asyncio.run(run())
