"""场景模板选择及通用创作资料的兼容性。"""

import pytest

from backend.app.cloud.schema.resource.huoshan import (
    DEFAULT_SCRIPT_REQUEST, HuoshanToyStoryScriptParam, HuoshanToyStoryScriptResult, HuoshanToyStoryToyInfo,
)
from backend.app.cloud.service.resource.huoshan.prompt import SCENE_PROMPTS, ScenePrompt, build_script_messages


def test_scene_changes_system_rules_without_changing_user_materials():
    toy = HuoshanToyStoryToyInfo(toy_id=321, name='小狐狸', summary='好奇心强', system_prompt='温柔地回应朋友')
    story = build_script_messages(scene='story', toys=[toy], text='关于春天的互动')
    poetry = build_script_messages(scene='feihualing', toys=[toy], text='关于春天的互动')
    assert '20 到 30' in story[0]['content']
    assert '12 到 18' in poetry[0]['content']
    assert '真实古诗词原句' in poetry[0]['content']
    assert '关键字' in poetry[0]['content']
    assert story[1] == poetry[1]
    assert '[321]' in story[1]['content'] and '[1]' not in story[1]['content']
    assert '只输出台词' in story[0]['content'] and '只输出台词' in poetry[0]['content']


def test_user_materials_preserve_text_and_limit_role_descriptions():
    toy = HuoshanToyStoryToyInfo(toy_id=1, name='玩偶', summary='简介' * 100, system_prompt='性格' * 100)
    user = build_script_messages(scene='story', toys=[toy], text='用 {花} 字接诗，保留用户原话')[1]['content']
    assert '用 {花} 字接诗，保留用户原话' in user
    assert '简介' * 60 in user and '简介' * 61 not in user
    assert '性格' * 90 in user and '性格' * 91 not in user
    assert '"system_prompt":' in user and 'character_hint' not in user


@pytest.mark.parametrize('text', [None, '', '  '])
def test_empty_request_uses_a_default_that_fits_each_scene(text):
    for scene in ('story', 'feihualing'):
        param = HuoshanToyStoryScriptParam(toy_ids=[1], scene=scene, text=text)
        assert param.text == DEFAULT_SCRIPT_REQUEST
        assert '故事' not in param.text


def test_old_requests_and_cached_tasks_default_to_story():
    assert HuoshanToyStoryScriptParam(toy_ids=[1]).scene == 'story'
    result = HuoshanToyStoryScriptResult.model_validate({
        'task_id': 'old', 'toy_ids': [1], 'text': '旧故事', 'model': 'test',
        'is_completed': False, 'task_status': 1,
    })
    assert result.scene == 'story'


@pytest.mark.parametrize('scene', ['', 'unknown', '../story', None])
def test_unknown_scene_is_rejected(scene):
    with pytest.raises(ValueError):
        HuoshanToyStoryScriptParam(toy_ids=[1], scene=scene)


def test_scene_defaults_are_selected_without_hardcoded_conditions():
    toy = HuoshanToyStoryToyInfo(toy_id=1, name='玩偶')
    for scene, prompt in SCENE_PROMPTS.items():
        param = HuoshanToyStoryScriptParam(toy_ids=[1], scene=scene)
        messages = build_script_messages(scene=param.scene, toys=[toy], text=param.text)
        assert prompt.default_request in messages[1]['content']
        assert DEFAULT_SCRIPT_REQUEST not in messages[1]['content']
        assert prompt.default_length in messages[0]['content']


def test_new_scene_configuration_is_used_by_validation_and_generation(monkeypatch):
    monkeypatch.setitem(SCENE_PROMPTS, 'riddle', ScenePrompt(
        name='猜谜', system_prompt='你是儿童猜谜主持人。请让玩偶互相猜谜。',
        default_request='请出一个动物谜语并给出答案。', default_length='生成 8 到 12 行台词',
    ))
    param = HuoshanToyStoryScriptParam(toy_ids=[1], scene='riddle')
    toy = HuoshanToyStoryToyInfo(toy_id=1, name='小狐狸')
    system, user = build_script_messages(scene=param.scene, toys=[toy], text=param.text)
    assert '儿童猜谜主持人' in system['content']
    assert '8 到 12' in system['content'] and '20 到 30' not in system['content']
    assert '动物谜语' in user['content']
    custom = build_script_messages(scene=param.scene, toys=[toy], text='只猜水果谜语')
    assert '只猜水果谜语' in custom[1]['content'] and '动物谜语' not in custom[1]['content']
    cached = HuoshanToyStoryScriptResult.model_validate({
        'task_id': 'riddle-task', 'toy_ids': [1], 'scene': 'riddle', 'text': param.text,
        'model': 'test', 'is_completed': False, 'task_status': 1,
    })
    assert cached.scene == 'riddle'


def test_scene_options_in_api_schema_match_registered_templates():
    for model in (HuoshanToyStoryScriptParam, HuoshanToyStoryScriptResult):
        assert model.model_json_schema()['properties']['scene']['enum'] == list(SCENE_PROMPTS)


def test_message_builder_rejects_invalid_scene_and_empty_roles():
    toy = HuoshanToyStoryToyInfo(toy_id=1, name='玩偶')
    with pytest.raises(ValueError, match='不支持的对话场景'):
        build_script_messages(scene='unknown', toys=[toy], text='创作要求')
    with pytest.raises(ValueError, match='至少需要一个玩偶'):
        build_script_messages(scene='story', toys=[], text='创作要求')
