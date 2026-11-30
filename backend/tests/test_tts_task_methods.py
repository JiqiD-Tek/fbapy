"""验证 V2、V3 流服务可以复用已有令牌启动任务或等待完成。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts import tts_stream_v2, tts_stream_v3, tts_v2, tts_v3
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import TTSCache
from backend.common.exception import errors


@pytest.fixture(params=[
    (tts_stream_v2.TTSStreamV2Service, tts_v2),
    (tts_stream_v3.TTSStreamV3Service, tts_v3),
    (tts_v2.TTSV2Service, tts_v2),
    (tts_v3.TTSV3Service, tts_v3),
])
def service_context(request, monkeypatch):
    service_class, parent_module = request.param
    cache = TTSCache()
    instance = service_class()
    monkeypatch.setattr(parent_module, 'tts_cache', cache)
    monkeypatch.setattr(parent_module, 'get_voice_project_for_speaker', lambda speaker: SimpleNamespace(api_key='test-key'))
    return instance, cache


def test_query_uses_existing_token_returns_immediately_and_rejects_duplicates(service_context, monkeypatch):
    service, cache = service_context

    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        request_id = await cache.create_new_request()
        create_cache = AsyncMock(wraps=cache.create_new_request)
        monkeypatch.setattr(cache, 'create_new_request', create_cache)
        obj = HuoshanStreamTTSParam(text='[happy]你好', speaker=' speaker ')

        async def synthesize(**kwargs):
            assert kwargs == {'obj': obj, 'speaker': 'speaker', 'api_key': 'test-key', 'request_id': request_id}
            started.set()
            await cache.append_audio_delta(b'first', request_id=request_id)
            await release.wait()
            await cache.append_audio_delta(b'-last', request_id=request_id)
            await cache.finish_request(request_id=request_id)

        monkeypatch.setattr(service, '_run_stream_task', synthesize)
        result = await service.query(obj=obj, request_id=f' {request_id} ')
        assert result.request_id == request_id
        task = service._tasks[request_id]
        await started.wait()
        assert not task.done()
        for method in (service.query, service.query_and_wait):
            with pytest.raises(errors.ConflictError):
                await method(obj=obj, request_id=request_id)
        create_cache.assert_not_awaited()
        release.set()
        await task
        assert await cache.get_audio_bytes(request_id=request_id) == b'first-last'
        assert await cache.get_audio_bytes(request_id=request_id) == b'first-last'
        await asyncio.sleep(0)
        assert not service._tasks

    asyncio.run(run())


def test_query_and_wait_waits_until_audio_is_finished(service_context, monkeypatch):
    service, cache = service_context

    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        request_id = await cache.create_new_request()

        async def synthesize(**kwargs):
            started.set()
            await release.wait()
            await cache.append_audio_delta(b'complete-audio', request_id=kwargs['request_id'])
            await cache.finish_request(request_id=kwargs['request_id'])

        monkeypatch.setattr(service, '_run_stream_task', synthesize)
        obj = HuoshanStreamTTSParam(text='你好', speaker='speaker')
        waiter = asyncio.create_task(service.query_and_wait(obj=obj, request_id=request_id))
        await started.wait()
        assert not waiter.done()
        release.set()
        result = await waiter
        assert result.request_id == request_id
        assert await cache.get_audio_bytes(request_id=request_id) == b'complete-audio'

    asyncio.run(run())


def test_query_and_wait_observes_task_exceptions(service_context, monkeypatch):
    service, cache = service_context

    async def run():
        request_id = await cache.create_new_request()
        monkeypatch.setattr(service, '_run_stream_task', AsyncMock(side_effect=RuntimeError('合成失败')))
        with pytest.raises(RuntimeError, match='合成失败'):
            await service.query_and_wait(
                obj=HuoshanStreamTTSParam(text='你好', speaker='speaker'), request_id=request_id,
            )

    asyncio.run(run())


@pytest.mark.parametrize('method_name', ['query', 'query_and_wait'])
def test_empty_token_is_rejected(service_context, method_name):
    service, _ = service_context
    with pytest.raises(errors.RequestError, match='request_id'):
        asyncio.run(getattr(service, method_name)(
            obj=HuoshanStreamTTSParam(text='你好', speaker='speaker'), request_id=' ',
        ))
    assert not service._tasks
