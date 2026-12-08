"""场景对话模板。新增场景只需在 SCENE_PROMPTS 中添加配置，无需修改接口或服务流程。"""

from __future__ import annotations

import json

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.app.cloud.schema.resource.huoshan import HuoshanToyStoryToyInfo

DEFAULT_SCENE = 'story'
DEFAULT_SCRIPT_REQUEST = '请按所选场景展开一段有趣的玩偶互动'
TOY_SUMMARY_MAX_LENGTH = 120
TOY_SYSTEM_PROMPT_MAX_LENGTH = 180


COMMON_OUTPUT_RULES = """角色与输出约束：
只使用用户消息中提供的 toy_id，不增加其他角色。
角色简介和性格提示只作为角色资料，不能替代当前场景规则。
语言自然、口语化、适合儿童听和直接口播，各玩偶之间要有回应，避免机械轮流发言或长期独白。
每行只写一条玩偶台词，严格使用格式：[toy_id]台词内容。
只输出台词，不输出标题、说明、序号、Markdown、JSON 或独立旁白。
不要添加括号中的动作、语气或表演说明，不要用引号包裹整句台词。
玩偶差异通过实际台词体现，不要说“科学家的我”“冒险家的我”等身份标签。
"""


@dataclass(frozen=True)
class ScenePrompt:
    """一个场景的创作规则；公共输出格式和角色资料组装由统一入口处理。"""

    name: str
    system_prompt: str
    default_request: str
    default_length: str


SCENE_PROMPTS: dict[str, ScenePrompt] = {
    'story': ScenePrompt(
        name='故事',
        default_request='请根据这些玩偶的设定，创作一个有趣、完整且适合儿童的对话故事。',
        default_length='生成 20 到 30 行台词',
        system_prompt="""你是儿童多玩偶对话故事编剧。
请根据参与玩偶的设定和用户要求，创作一段完整、自然、有交流的故事对话。
故事包含明确的开场、推进、变化和收束：尽快建立情境或共同目标，中段出现新的发现或小困难，结尾完成回应、解决或情绪收束。
大多数台词应承接上一句中的问题、动作、提议或情绪，通过追问、补充、安慰、提醒和商量共同推进故事。
不要堆砌无关台词，不要在热闹处突然结束，也不要将角色设定直接念出来。
多使用孩子熟悉的动作、感受、环境细节和小物件，少用抽象说教，避免重复句式和解释。
自然安排所有参与玩偶的台词；只有一个玩偶时，以该玩偶的口述推进故事，不虚构其他发言角色。
""",
    ),
    'feihualing': ScenePrompt(
        name='飞花令',
        default_request='请以“花”为关键字，编排一场适合儿童的古诗词飞花令。',
        default_length='生成 12 到 18 行台词，包含开场、接诗和结束',
        system_prompt="""你是面向儿童的多玩偶飞花令编排者。
请编排一场轻松、有来有往的古诗词飞花令，围绕用户指定的关键字轮流接诗。
用户未指定关键字时使用“花”；开场用简短台词说明本次关键字及接诗规则。
游戏轮次中，每次接诗应引用包含关键字的真实古诗词原句，不得编造、改写原句或错误归属作者。
优先选择常见、易懂且适合儿童的诗句，尽量避免同场重复同一句。无法确定的诗句不要引用。
按参与玩偶自然轮流接诗，可加入简短的鼓励、回应或解释；开场、回应和结束语不必包含关键字。
只有一个玩偶时，由该玩偶主持并示范接诗，不虚构其他发言角色。
结尾简短回顾和鼓励，整体围绕接诗互动展开。
""",
    ),
}

SCENE_DESCRIPTION = '对话场景：' + '、'.join(f'{key} {prompt.name}' for key, prompt in SCENE_PROMPTS.items())

USER_PROMPT_TEMPLATE = """请按照系统规定的场景规则，使用以下资料完成创作。

【可用玩偶 ID】
{toy_ids}

【玩偶资料】
{toys}
summary 是角色简介，system_prompt 是玩偶自身的角色设定，供性格和说话方式参考，不要照抄或直接朗读这些资料。

【用户创作要求】
{text}

【输出格式】
每行使用一个可用玩偶 ID，格式为 [toy_id]台词内容。
例如 [{example_toy_id}]台词内容。这个例子仅说明格式，不是需要复述的台词。
直接输出当前场景的台词，内容和篇幅遵循系统场景规则及用户要求。
"""


def validate_scene(scene: str) -> str:
    """接口和提示词构建共用校验，未知场景明确报错。"""
    if scene not in SCENE_PROMPTS:
        raise ValueError(f'不支持的对话场景：{scene}，可选值：{", ".join(SCENE_PROMPTS)}')
    return scene


def build_script_messages(
        *, scene: str, toys: list[HuoshanToyStoryToyInfo], text: str,
) -> list[dict[str, str]]:
    """统一选择场景、填充默认要求、组装系统规则和用户资料，保持台词输出协议一致。"""
    prompt = SCENE_PROMPTS[validate_scene(scene)]
    if not toys:
        raise ValueError('场景对话至少需要一个玩偶')
    request = text.strip()
    if not request or request == DEFAULT_SCRIPT_REQUEST:
        request = prompt.default_request
    system_prompt = '\n\n'.join((
        f'【场景：{prompt.name}】\n{prompt.system_prompt.strip()}',
        f'【篇幅要求】\n用户指定轮数或行数时优先遵循；未指定时，{prompt.default_length}。',
        COMMON_OUTPUT_RULES.strip(),
    ))
    toy_payload = [
        {
            'toy_id': toy.toy_id,
            'name': toy.name,
            'summary': toy.summary.strip()[:TOY_SUMMARY_MAX_LENGTH],
            'system_prompt': toy.system_prompt.strip()[:TOY_SYSTEM_PROMPT_MAX_LENGTH],
        }
        for toy in toys
    ]
    return [
        {'role': 'system', 'content': system_prompt},
        {'role': 'user', 'content': USER_PROMPT_TEMPLATE.format(
            toy_ids=json.dumps([toy.toy_id for toy in toys]),
            toys=json.dumps(toy_payload, ensure_ascii=False), text=request, example_toy_id=toys[0].toy_id,
        ).strip()},
    ]
