"""玩偶故事只通过 toy_ids 选择参与角色，覆盖任务提交和流式生成。"""

import asyncio
import json

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.cloud.schema.resource.huoshan import HuoshanToyStoryScriptParam, HuoshanToyStoryScriptResult
from backend.app.cloud.service.resource.huoshan.service import HuoshanVoiceService
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.toy_service import toy_service
from backend.common.providers.doubao import doubao_provider
from backend.database.redis import redis_client


@pytest.mark.parametrize('toy_ids', [[1], [1, 2]])
@pytest.mark.parametrize('scene', ['story', 'feihualing'])
def test_submit_and_generate_story_with_toy_ids(monkeypatch, toy_ids, scene):
    async def run():
        service = HuoshanVoiceService()
        toys = [SimpleNamespace(
            id=toy_id, name=f'玩偶{toy_id}', summary='爱冒险', system_prompt='温柔友好',
            voice_id=f'voice-{toy_id}', resource_id=None, voice_name='测试声音', speech_rate=0, loudness_rate=0,
        ) for toy_id in toy_ids]
        monkeypatch.setattr(toy_service, 'get_toys_by_ids', AsyncMock(return_value=toys))
        start = MagicMock()
        monkeypatch.setattr(service, '_start_toy_story_script_processing', start)
        cache = {}

        async def save(key, value, **kwargs):
            cache[key] = value

        async def read(key):
            return cache[key]

        async def read_many(keys):
            return [cache.get(key) for key in keys]

        monkeypatch.setattr(redis_client, 'set', save)
        monkeypatch.setattr(redis_client, 'get', read)
        monkeypatch.setattr(redis_client, 'mget', read_many)
        obj = HuoshanToyStoryScriptParam(toy_ids=toy_ids + toy_ids, scene=scene, text='一起找星星')
        submitted = await service.submit_toy_story_script(db=None, obj=obj)
        assert submitted.toy_ids == toy_ids
        assert set(obj.model_dump()) == {'toy_ids', 'scene', 'text'}
        assert submitted.scene == scene
        start.assert_called_once_with(submitted.task_id)
        assert 'c_toy_id' not in submitted.model_dump()
        assert 'c_toy_id' not in json.loads(next(iter(cache.values())))
        assert json.loads(next(iter(cache.values())))['scene'] == scene

        messages_sent = []

        async def stream(messages, **kwargs):
            messages_sent.extend(messages)
            for toy_id in toy_ids:
                yield f'[{toy_id}]我们一起找星星吧。\n'

        monkeypatch.setattr(doubao_provider, 'stream_chat', stream)
        monkeypatch.setattr(tts_cache, 'create_new_request', AsyncMock(side_effect=[f'tts-{i}' for i in toy_ids]))
        settle = AsyncMock()
        monkeypatch.setattr(service, '_record_completed_toy_story_usage', settle)

        # 直接消费后台保存协程，避免本次检查调用音频和对象存储服务。
        def close_background(coroutine, **kwargs):
            coroutine.close()

        monkeypatch.setattr('backend.app.cloud.service.resource.huoshan.service.asyncio.create_task', close_background)
        completed = await service._process_toy_story_script(submitted.task_id)
        assert completed.is_completed
        assert completed.error_message is None
        assert completed.scene == scene
        assert [line.toy_id for line in completed.lines] == toy_ids
        settle.assert_awaited_once()
        for message in messages_sent:
            assert 'C 位' not in message['content'] and 'C位' not in message['content']
            assert '中心' not in message['content']
        for toy_id in toy_ids:
            assert f'"toy_id": {toy_id}' in messages_sent[1]['content']
        assert ('对话故事编剧' if scene == 'story' else '飞花令编排者') in messages_sent[0]['content']
        assert '20 到 30' not in messages_sent[1]['content']
        assert (await service.get_toy_story_script(submitted.task_id)).scene == scene

    asyncio.run(run())


def test_story_schemas_and_old_task_cache_have_no_center_field():
    for schema in (HuoshanToyStoryScriptParam, HuoshanToyStoryScriptResult):
        assert 'c_toy_id' not in schema.model_json_schema()['properties']
    result = HuoshanToyStoryScriptResult.model_validate({
        'task_id': 'old-task', 'toy_ids': [1, 2], 'text': '一起冒险', 'model': 'test',
        'is_completed': False, 'task_status': 1, 'c_toy_id': 1,
    })
    assert result.toy_ids == [1, 2]
    assert 'c_toy_id' not in result.model_dump()
