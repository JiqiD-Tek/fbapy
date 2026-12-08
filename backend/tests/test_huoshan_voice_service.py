"""验证声音查询、剧本状态和 V3 故事合成的业务流程。"""

import asyncio

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.cloud.schema.resource.huoshan import (
    HuoshanStorySynthesisParam, HuoshanToyStoryScriptResult, HuoshanVoiceListParam,
)
from backend.app.cloud.service.resource.huoshan import service as module
from backend.app.cloud.service.resource.huoshan import audio_tools
from backend.app.cloud.service.resource.huoshan.service import HuoshanVoiceService
from backend.common.exception import errors
from backend.database.redis import redis_client


@pytest.fixture
def task_cache(monkeypatch):
    cache = {}

    async def save(key, value, **kwargs):
        cache[key] = value

    async def read(key):
        return cache.get(key)

    async def read_many(keys):
        return [cache.get(key) for key in keys]

    monkeypatch.setattr(redis_client, 'set', save)
    monkeypatch.setattr(redis_client, 'get', read)
    monkeypatch.setattr(redis_client, 'mget', read_many)
    return cache


@pytest.mark.parametrize('failure', [None, 'tts', 'empty_audio', 'upload', 'cancel'])
@pytest.mark.parametrize('with_bgm', [False, True])
def test_v3_story_synthesis_status_and_audio(monkeypatch, task_cache, failure, with_bgm):
    async def run():
        service = HuoshanVoiceService()
        monkeypatch.setattr(module, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(name='test', api_key='key'))
        monkeypatch.setattr(module, 'get_public_voice', lambda _: SimpleNamespace(name='测试声音'))
        start = MagicMock()
        monkeypatch.setattr(service, '_start_story_synthesis_processing', start)
        monkeypatch.setattr(module.song_service, 'get_song', AsyncMock(return_value=SimpleNamespace(
            id=1, title='背景音乐', play_url='https://example.com/bgm.mp3', artist=None, duration=30,
        )))
        mix = AsyncMock(return_value=b'mixed')
        monkeypatch.setattr(service, '_mix_story_audio', mix)
        synthesize = AsyncMock(return_value=b'' if failure == 'empty_audio' else b'speech')
        if failure == 'tts':
            synthesize.side_effect = errors.GatewayError(msg='合成失败')
        elif failure == 'cancel':
            synthesize.side_effect = asyncio.CancelledError()
        monkeypatch.setattr(module.tts_v3_service, 'synthesize', synthesize)
        upload = AsyncMock(return_value=None if failure == 'upload' else 'https://example.com/story.mp3')
        monkeypatch.setattr(module.oss_client, 'upload_bytes', upload)

        obj = HuoshanStorySynthesisParam(
            story_content='一个完整的故事', speaker='voice', bgm_song_id=1 if with_bgm else None,
            speech_rate=10, loudness_rate=-10,
        )
        submitted = await service.synthesize_story(db=None, obj=obj)
        assert submitted.task_status == 1 and not submitted.is_completed
        assert submitted.resource_id is None
        start.assert_called_once()
        if failure == 'cancel':
            with pytest.raises(asyncio.CancelledError):
                await service._process_story_synthesis(submitted.task_id, obj)
        else:
            await service._process_story_synthesis(submitted.task_id, obj)
        result = await service.get_story_synthesis(task_id=submitted.task_id)
        assert result.task_status == (3 if failure else 2)
        assert result.is_completed == (failure is None)
        tts_obj = synthesize.await_args.args[0]
        assert (tts_obj.text, tts_obj.speaker, tts_obj.speech_rate, tts_obj.loudness_rate) == (
            obj.story_content, obj.speaker, 10, -10,
        )
        if failure:
            assert result.download_url is None and result.error_message
            if failure in {'tts', 'cancel', 'empty_audio'}:
                upload.assert_not_awaited()
        else:
            assert result.download_url == 'https://example.com/story.mp3'
            assert upload.await_args.kwargs['data'] == (b'mixed' if with_bgm else b'speech')
            assert mix.await_count == int(with_bgm)

    asyncio.run(run())


def test_missing_api_key_fails_before_creating_task(monkeypatch, task_cache):
    async def run():
        service = HuoshanVoiceService()
        monkeypatch.setattr(module, 'get_voice_project_for_speaker', lambda _: SimpleNamespace(name='test', api_key=''))
        with pytest.raises(errors.ServerError):
            await service.synthesize_story(db=None, obj=HuoshanStorySynthesisParam(story_content='故事', speaker='voice'))
        assert not task_cache

    asyncio.run(run())


def _script_result():
    return HuoshanToyStoryScriptResult(
        task_id='script', toy_ids=[1], text='一起冒险', model='test', is_completed=False, task_status=1,
        toys=[{'toy_id': 1, 'name': '玩偶', 'speaker': 'voice'}],
    )


@pytest.mark.parametrize('failure', ['empty', 'billing', 'unknown_toy', 'cancel'])
def test_failed_script_is_never_marked_completed(monkeypatch, task_cache, failure):
    async def run():
        service = HuoshanVoiceService()
        result = _script_result()
        await service._save_toy_story_script_task_result(result)

        async def stream(*args, **kwargs):
            if failure == 'cancel':
                raise asyncio.CancelledError()
            if failure != 'empty':
                yield '[9]未知玩偶\n' if failure == 'unknown_toy' else '[1]一起冒险\n'

        monkeypatch.setattr(module.doubao_provider, 'stream_chat', stream)
        monkeypatch.setattr(module.tts_cache, 'create_new_request', AsyncMock(return_value='token'))
        settle = AsyncMock(side_effect=errors.GatewayError(msg='扣费失败') if failure == 'billing' else None)
        monkeypatch.setattr(service, '_record_completed_toy_story_usage', settle)
        if failure == 'cancel':
            with pytest.raises(asyncio.CancelledError):
                await service._process_toy_story_script('script')
        else:
            await service._process_toy_story_script('script')
        saved = await service.get_toy_story_script('script')
        assert saved.task_status == 3 and not saved.is_completed and saved.error_message
        assert settle.await_count == int(failure == 'billing')

    asyncio.run(run())


def test_script_cache_keeps_text_tokens_and_internal_billing_fields(monkeypatch, task_cache):
    async def run():
        result = _script_result().model_copy(update={'device_did': 'device', 'billing_user_id': 100})
        # 使用模型校验模拟旧缓存中已保存的结构化台词。
        result = HuoshanToyStoryScriptResult.model_validate({
            **result.model_dump(), 'device_did': 'device', 'billing_user_id': 100,
            'lines': [{'toy_id': 1, 'text': '看看这个标记[1]，再往前走。', 'tts_token': 'token', 'tts_status': True}],
        })
        service = HuoshanVoiceService()
        await service._save_toy_story_script_task_result(result)
        saved = await service.get_toy_story_script('script')
        assert len(saved.lines) == 1 and saved.lines[0].tts_token == 'token'
        assert saved.lines[0].text == result.lines[0].text and saved.lines[0].tts_status
        assert saved.billing_user_id == 100 and saved.device_did == 'device'
        assert 'billing_user_id' not in saved.model_dump() and 'device_did' not in saved.model_dump()

    asyncio.run(run())


def test_tts_submission_failure_remains_retryable_and_unknown_token_is_rejected(monkeypatch, task_cache):
    async def run():
        service = HuoshanVoiceService()
        result = _script_result()
        result = HuoshanToyStoryScriptResult.model_validate({
            **result.model_dump(), 'lines': [{'toy_id': 1, 'text': '你好', 'tts_token': 'token'}],
        })
        await service._save_toy_story_script_task_result(result)
        query = AsyncMock(side_effect=errors.GatewayError(msg='提交失败'))
        monkeypatch.setattr(module.tts_v3_service, 'query', query)
        with pytest.raises(errors.GatewayError):
            await service.submit_tts_task(task_id='script', token='token')
        assert not (await service.get_toy_story_script('script')).lines[0].tts_status
        query.side_effect = None
        await service.submit_tts_task(task_id='script', token='token')
        assert (await service.get_toy_story_script('script')).lines[0].tts_status
        await service.submit_tts_task(task_id='script', token='token')
        assert query.await_count == 2
        with pytest.raises(errors.NotFoundError):
            await service.submit_tts_task(task_id='script', token='missing')

    asyncio.run(run())


def test_tts_submission_preserves_concurrent_script_progress(monkeypatch, task_cache):
    async def run():
        service = HuoshanVoiceService()
        result = HuoshanToyStoryScriptResult.model_validate({
            **_script_result().model_dump(),
            'lines': [{'toy_id': 1, 'text': '第一句', 'tts_token': 'first'}],
        })
        await service._save_toy_story_script_task_result(result)

        async def query(**kwargs):
            complete = HuoshanToyStoryScriptResult.model_validate({
                **result.model_dump(),
                'is_completed': True,
                'task_status': 2,
                'lines': [
                    result.lines[0].model_dump(),
                    {'toy_id': 1, 'text': '第二句', 'tts_token': 'second'},
                ],
            })
            await service._save_toy_story_script_task_result(complete)

        monkeypatch.setattr(module.tts_v3_service, 'query', query)
        await service.submit_tts_task(task_id='script', token='first')
        saved = await service.get_toy_story_script('script')
        assert saved.is_completed
        assert [(line.tts_token, line.tts_status) for line in saved.lines] == [('first', True), ('second', False)]

    asyncio.run(run())


def test_voice_lookup_normalizes_alias_and_closes_client(monkeypatch):
    async def run():
        service = HuoshanVoiceService()
        client = MagicMock()
        client.batch_list_mega_tts_train_status = AsyncMock(return_value={'result': {'statuses': [{
            'speaker_id': 'speaker', 'state': 'Success', 'model_type_details': [{'resource_id': 'seed-icl-2.0'}],
        }]}})
        client.close = AsyncMock()
        monkeypatch.setattr(service, '_create_openapi_client', lambda: client)
        monkeypatch.setattr(module, 'get_voice_name', lambda _: '声音别名')
        statuses = await service.list_clone_voice_statuses(HuoshanVoiceListParam())
        assert statuses[0].speaker_alias == '声音别名'
        assert statuses[0].resource_id == 'seed-icl-2.0'
        client.close.assert_awaited_once()
        client.batch_list_mega_tts_train_status.side_effect = module.HuoshanOpenAPIError(
            status_code=404, code='NotFound', message='声音不存在',
        )
        with pytest.raises(errors.NotFoundError):
            await service.list_clone_voice_statuses(HuoshanVoiceListParam())
        assert client.close.await_count == 2

    asyncio.run(run())


def test_script_audio_uses_v3_and_preserves_line_timeline(monkeypatch):
    async def run():
        result = HuoshanToyStoryScriptResult.model_validate({
            **_script_result().model_dump(),
            'lines': [
                {'toy_id': 1, 'text': '第一句', 'tts_token': 'first'},
                {'toy_id': 1, 'text': '第二句', 'tts_token': 'second'},
            ],
        })
        query = AsyncMock()
        monkeypatch.setattr(audio_tools.tts_v3_service, 'query_and_wait', query)
        monkeypatch.setattr(audio_tools.tts_cache, 'get_audio_bytes', AsyncMock(side_effect=[b'first', b'second']))
        durations = iter([1.25, 2.5])
        monkeypatch.setattr(audio_tools, 'probe_audio_duration', lambda _: next(durations))

        def concatenate(paths, output):
            output.write_bytes(b''.join(path.read_bytes() for path in paths))

        monkeypatch.setattr(audio_tools, 'concatenate_audio_segments', concatenate)
        upload = AsyncMock(return_value='https://example.com/complete.mp3')
        monkeypatch.setattr(audio_tools.oss_client, 'upload_bytes', upload)
        content, url = await audio_tools.script_audio_builder.build(result)
        assert query.await_count == 2
        assert [call.kwargs['request_id'] for call in query.await_args_list] == ['first', 'second']
        assert [line.start_at for line in content] == ['00:00:00.000', '00:00:01.250']
        assert [line.end_at for line in content] == ['00:00:01.250', '00:00:03.750']
        assert audio_tools.script_audio_builder.get_content_duration(content) == 4
        assert url == 'https://example.com/complete.mp3'
        assert upload.await_args.kwargs['data'] == b'firstsecond'

    asyncio.run(run())


def test_script_audio_does_not_upload_after_tts_failure(monkeypatch):
    async def run():
        result = HuoshanToyStoryScriptResult.model_validate({
            **_script_result().model_dump(), 'lines': [{'toy_id': 1, 'text': '一句话', 'tts_token': 'token'}],
        })
        monkeypatch.setattr(audio_tools.tts_v3_service, 'query_and_wait', AsyncMock(
            side_effect=errors.GatewayError(msg='语音流中断'),
        ))
        upload = AsyncMock()
        monkeypatch.setattr(audio_tools.oss_client, 'upload_bytes', upload)
        with pytest.raises(errors.GatewayError):
            await audio_tools.script_audio_builder.build(result)
        upload.assert_not_awaited()

    asyncio.run(run())
