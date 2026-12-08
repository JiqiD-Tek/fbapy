"""火山声音目录、项目归属和公共声音接口的回归检查。"""

import asyncio

import pytest

from backend.app.cloud.api.v1.resource.huoshan import list_huoshan_public_voices
from backend.app.cloud.service.resource.huoshan import config


def test_all_clone_voices_resolve_to_their_declared_project():
    ids = [voice.id for project in config.VOICE_PROJECTS for voice in project.voices]
    # 重复声音 ID 会使 TTS 使用错误的项目凭证，目录更新时应明确暴露问题。
    assert len(ids) == len(set(ids))
    for project in config.VOICE_PROJECTS:
        for voice in project.voices:
            assert config.get_voice_project_for_speaker(f' {voice.id} ') is project
            assert config.get_voice_name(voice.id) == voice.name
            assert config.get_public_voice(voice.id) is None


@pytest.mark.parametrize(('speaker', 'name', 'project_name'), [
    ('S_GKcK2x2X1', '沙悟净', 'default'),
    ('S_DKcK2x2X1', '狐狸-Pax3', 'default'),
    ('S_ZaTgyDOZ1', '西游记旁白', 'JS61'),
    ('S_7V2ryDOZ1', '海豹-卡卡', 'JS61'),
])
def test_known_clone_voice_names_and_projects(speaker, name, project_name):
    assert config.get_voice_name(speaker) == name
    assert config.get_voice_project_for_speaker(speaker).name == project_name


def test_public_voices_keep_their_versions_and_default_project():
    voices = config.list_public_voices()
    ids = {voice.id for voice in voices}
    assert len(ids) == len(voices)
    assert ids.isdisjoint(voice.id for project in config.VOICE_PROJECTS for voice in project.voices)
    for voice in voices:
        assert config.get_public_voice(f' {voice.id} ') is voice
        assert config.get_voice_name(voice.id) == voice.name
        assert config.get_voice_project_for_speaker(voice.id).name == config.DEFAULT_PROJECT_NAME
        assert voice.resource_id in {config.TTS_RESOURCE_ID_V1, config.TTS_RESOURCE_ID_V2}
    assert config.get_public_voice('zh_male_tiancaitongsheng_mars_bigtts').resource_id == 'seed-tts-1.0'
    assert config.get_public_voice('zh_male_tiancaitongsheng_uranus_bigtts').resource_id == 'seed-tts-2.0'


@pytest.mark.parametrize('speaker', [None, '', '  ', 'unregistered-speaker'])
def test_unknown_voice_uses_default_project_without_inventing_a_name(speaker):
    assert config.get_voice_project_for_speaker(speaker).name == config.DEFAULT_PROJECT_NAME
    assert config.get_voice_name(speaker) is None
    assert config.get_public_voice(speaker) is None


def test_public_voice_response_order_and_fields_are_preserved():
    response = asyncio.run(list_huoshan_public_voices())
    assert [(item.speaker, item.name, item.resource_id) for item in response.data] == [
        (voice.id, voice.name, voice.resource_id) for voice in config.list_public_voices()
    ]


def test_project_repr_omits_credentials():
    project = config.VoiceProject(
        name='test', app_id='app', access_token='test-access-token', api_key='test-api-key',
    )
    assert 'test-access-token' not in repr(project) and 'test-api-key' not in repr(project)
