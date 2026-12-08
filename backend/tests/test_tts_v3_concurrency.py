"""同一台词的播放和音频构建共用合成任务与完整音频。"""

import asyncio

from types import SimpleNamespace

import pytest

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam
from backend.app.cloud.service.resource.huoshan.tts import tts_v3
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import TTSCache
from backend.common.exception import errors


@pytest.mark.parametrize('failure', [False, True])
def test_same_request_reuses_running_task_and_finished_audio(monkeypatch, failure):
    async def run():
        cache = TTSCache()
        monkeypatch.setattr(tts_v3, 'tts_cache', cache)
        monkeypatch.setattr(tts_v3, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(api_key='key'))
        service = tts_v3.TTSV3Service()
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def synthesize(**kwargs):
            calls.append(kwargs['request_id'])
            started.set()
            await release.wait()
            if failure:
                await cache.discard_request(request_id=kwargs['request_id'])
                raise errors.GatewayError(msg='上游合成失败')
            await cache.append_audio_delta(b'full-audio', request_id=kwargs['request_id'])
            await cache.finish_request(request_id=kwargs['request_id'])

        monkeypatch.setattr(service, '_run_stream_task', synthesize)
        token = await cache.create_new_request()
        obj = HuoshanStreamTTSParam(speaker='speaker', text='同一句台词')
        await service.query(obj, token)
        await started.wait()
        first = asyncio.create_task(service.query_and_wait(obj, token))
        second = asyncio.create_task(service.query_and_wait(obj, token))
        await asyncio.sleep(0)
        assert (await service.query(obj, token)).request_id == token
        assert not first.done() and not second.done()
        release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert calls == [token]
        if failure:
            assert all(isinstance(result, errors.GatewayError) for result in results)
            assert not cache.is_finished(token)
            with pytest.raises(errors.NotFoundError):
                await cache.get_audio_bytes(request_id=token)
        else:
            assert all(result.request_id == token for result in results)
            assert (await service.query(obj, token)).request_id == token
            assert (await service.query_and_wait(obj, token)).request_id == token
            assert calls == [token]
            assert await asyncio.wait_for(asyncio.gather(
                cache.get_audio_bytes(request_id=token), cache.get_audio_bytes(request_id=token),
            ), timeout=2) == [b'full-audio', b'full-audio']

    asyncio.run(run())


def test_cancelling_one_waiter_does_not_cancel_shared_synthesis(monkeypatch):
    async def run():
        cache = TTSCache()
        monkeypatch.setattr(tts_v3, 'tts_cache', cache)
        monkeypatch.setattr(tts_v3, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(api_key='key'))
        service = tts_v3.TTSV3Service()
        started, release = asyncio.Event(), asyncio.Event()

        async def synthesize(**kwargs):
            started.set()
            await release.wait()
            await cache.append_audio_delta(b'audio', request_id=kwargs['request_id'])
            await cache.finish_request(request_id=kwargs['request_id'])

        monkeypatch.setattr(service, '_run_stream_task', synthesize)
        token = await cache.create_new_request()
        obj = HuoshanStreamTTSParam(speaker='speaker', text='台词')
        first = asyncio.create_task(service.query_and_wait(obj, token))
        await started.wait()
        second = asyncio.create_task(service.query_and_wait(obj, token))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not service._tasks[token].cancelled()
        release.set()
        assert (await asyncio.wait_for(second, timeout=2)).request_id == token
        assert await cache.get_audio_bytes(request_id=token) == b'audio'

    asyncio.run(run())


def test_early_playback_exit_keeps_prefix_for_complete_audio():
    async def run():
        cache = TTSCache()
        token = await cache.create_new_request()
        await cache.append_audio_delta(b'first', request_id=token)
        await cache.append_audio_delta(b'second', request_id=token)
        async with cache.stream_audio_generator(token) as stream:
            assert await anext(stream) == b'first'
        await cache.finish_request(request_id=token)
        assert await cache.get_audio_bytes(request_id=token) == b'firstsecond'

    asyncio.run(run())


def test_discarded_audio_is_not_returned_to_waiting_reader():
    async def run():
        cache = TTSCache()
        token = await cache.create_new_request()
        await cache.append_audio_delta(b'partial', request_id=token)
        async with cache.stream_audio_generator(token) as stream:
            assert await anext(stream) == b'partial'
            await cache.discard_request(request_id=token)
            with pytest.raises(errors.GatewayError):
                await anext(stream)

    asyncio.run(run())
