# -*- coding: UTF-8 -*-
"""火山声音目录与项目归属；配置在启动时读取，查询不执行外部请求。"""

from __future__ import annotations

from dataclasses import dataclass, field

from backend.core.conf import settings

DEFAULT_PROJECT_NAME = 'default'
# 公共
TTS_RESOURCE_ID_V1 = 'seed-tts-1.0'
TTS_RESOURCE_ID_V2 = 'seed-tts-2.0'
# 复刻
ICL_RESOURCE_ID_V1 = 'seed-icl-1.0'
ICL_RESOURCE_ID_V2 = 'seed-icl-2.0'


@dataclass(frozen=True, slots=True)
class VoiceProfile:
    """声音名称和资源信息；克隆声音的资源类型由声音管理接口查询。"""

    id: str
    name: str
    resource_id: str | None = None


@dataclass(frozen=True, slots=True)
class VoiceProject:
    """项目凭证和该项目下的克隆声音；凭证不进入对象的日志表示。"""

    name: str
    app_id: str
    access_token: str = field(repr=False)
    voices: tuple[VoiceProfile, ...] = ()
    api_key: str = field(default='', repr=False)


# 公共声音使用默认项目，新增声音时指定对应版本的资源 ID。
PUBLIC_VOICES: tuple[VoiceProfile, ...] = (
    VoiceProfile('en_male_corey_emo_v2_mars_bigtts', 'Corey', TTS_RESOURCE_ID_V1),
    VoiceProfile('zh_male_shaonianzixin_moon_bigtts', 'Brayan', TTS_RESOURCE_ID_V1),
    VoiceProfile('zh_male_tiancaitongsheng_mars_bigtts', '天才童声', TTS_RESOURCE_ID_V1),
    VoiceProfile('en_female_stokie_uranus_bigtts', 'Stokie 2.0', TTS_RESOURCE_ID_V2),
    VoiceProfile('zh_female_xiaohe_uranus_bigtts', '小何 2.0', TTS_RESOURCE_ID_V2),
    VoiceProfile('zh_female_linjianvhai_uranus_bigtts', '邻家女孩 2.0', TTS_RESOURCE_ID_V2),
    VoiceProfile('zh_male_tiancaitongsheng_uranus_bigtts', '天才童声 2.0', TTS_RESOURCE_ID_V2),
)

# 克隆声音只在所属项目声明一次，名称查询和 TTS 凭证选择共用该归属。
VOICE_PROJECTS: tuple[VoiceProject, ...] = (
    VoiceProject(
        name=DEFAULT_PROJECT_NAME,
        app_id=settings.BYTES_TTS_APPID.strip(),
        access_token=settings.BYTES_TTS_TOKEN.strip(),
        api_key=settings.BYTES_TTS3_API_KEY.strip(),
        voices=(
            VoiceProfile('S_FKcK2x2X1', '观音'),
            VoiceProfile('S_xKcK2x2X1', '孙悟空'),
            VoiceProfile('S_AKcK2x2X1', '猪八戒'),
            VoiceProfile('S_GKcK2x2X1', '沙悟净'),
            VoiceProfile('S_zKcK2x2X1', '沙悟净2'),
            VoiceProfile('S_CKcK2x2X1', '女妖精'),
            VoiceProfile('S_EKcK2x2X1', '狗-果果'),
            VoiceProfile('S_yKcK2x2X1', '企鹅-奇奇'),
            VoiceProfile('S_DKcK2x2X1', '狐狸-Pax3'),
            VoiceProfile('S_BKcK2x2X1', '珍棒'),
        ),
    ),
    VoiceProject(
        name='JS61',
        app_id=settings.JS61_BYTES_TTS_APPID.strip(),
        access_token=settings.JS61_BYTES_TTS_TOKEN.strip(),
        api_key=settings.JS61_BYTES_TTS3_API_KEY.strip(),
        voices=(
            VoiceProfile('S_ZaTgyDOZ1', '西游记旁白'),
            VoiceProfile('S_jz2iyDOZ1', '白龙马'),
            VoiceProfile('S_jBziyDOZ1', '唐僧'),
            VoiceProfile('S_bpthyDOZ1', '唐僧2'),
            VoiceProfile('S_RCrqyDOZ1', '旁大白'),
            VoiceProfile('S_7tAjyDOZ1', '旁大白2'),
            VoiceProfile('S_J6luyDOZ1', '狐狸-Pax'),
            VoiceProfile('S_fz5jyDOZ1', '狐狸-Pax2'),
            VoiceProfile('S_xgPpyDOZ1', '狐狸-Pax4'),
            VoiceProfile('S_r5toyDOZ1', '绵羊-绵绵'),
            VoiceProfile('S_7V2ryDOZ1', '海豹-卡卡'),
        ),
    ),
    # VoiceProject(
    #     name='JS61_1',
    #     app_id=settings.JS61_1_BYTES_TTS_APPID.strip(),
    #     access_token=settings.JS61_1_BYTES_TTS_TOKEN.strip(),
    #     api_key=settings.JS61_1_BYTES_TTS3_API_KEY.strip(),
    #     voices=(
    #         VoiceProfile('S_vDnBqJKn2', '李白'),
    #         VoiceProfile('S_pw5BqJKn2', '杜甫'),
    #         VoiceProfile('S_jpNAqJKn2', '王维'),
    #         VoiceProfile('S_5atAqJKn2', '苏轼'),
    #         VoiceProfile('S_1YjyqJKn2', '李清照'),
    #     ),
    # ),
)

_DEFAULT_PROJECT = next(project for project in VOICE_PROJECTS if project.name == DEFAULT_PROJECT_NAME)
_TTS_VOICES_BY_ID = {voice.id: voice for voice in PUBLIC_VOICES}
_ICL_VOICES_BY_ID = {
    voice.id: (voice, project)
    for project in VOICE_PROJECTS
    for voice in project.voices
}


def get_public_voice(speaker: str | None = None) -> VoiceProfile | None:
    """按声音 ID 查询公共声音，克隆声音和未知 ID 返回 None。"""
    return _TTS_VOICES_BY_ID.get((speaker or '').strip())


def get_voice_project_for_speaker(speaker: str | None = None) -> VoiceProject:
    """克隆声音使用所属项目；公共、空值及未登记的声音沿用默认项目。"""
    binding = _ICL_VOICES_BY_ID.get((speaker or '').strip())
    return binding[1] if binding is not None else _DEFAULT_PROJECT


def get_voice_name(speaker: str | None = None) -> str | None:
    """从同一声音目录中查询展示名称，未知或空声音返回 None。"""
    speaker_id = (speaker or '').strip()
    voice = _TTS_VOICES_BY_ID.get(speaker_id)
    if voice is None:
        binding = _ICL_VOICES_BY_ID.get(speaker_id)
        voice = binding[0] if binding is not None else None
    return (voice.name or None) if voice is not None else None


def list_public_voices() -> tuple[VoiceProfile, ...]:
    """按配置顺序返回公共声音，供公共声音接口使用。"""
    return PUBLIC_VOICES
