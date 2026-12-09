# -*- coding: UTF-8 -*-
"""火山声音、玩偶剧本和故事合成业务服务。"""

from __future__ import annotations

import asyncio
import json
import re
import uuid

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, NoReturn

from backend.app.cloud.schema.resource.huoshan import (
    HuoshanStoryBgmInfo,
    HuoshanStorySynthesisParam,
    HuoshanStorySynthesisResult,
    HuoshanStreamTTSParam,
    HuoshanToyStoryScriptLine,
    HuoshanToyStoryScriptParam,
    HuoshanToyStoryScriptResult,
    HuoshanToyStoryToyInfo,
    HuoshanVoiceListParam,
    HuoshanVoiceListResult,
    HuoshanVoiceStatus,
)
from backend.app.cloud.schema.resource.script import CreateScriptParam, ScriptResourceType
from backend.app.cloud.service.baby_service import baby_service
from backend.app.cloud.service.quota_service import quota_service
from backend.app.cloud.service.resource.huoshan.audio_tools import mix_audio_with_bgm, script_audio_builder
from backend.app.cloud.service.resource.huoshan.client import (
    HuoshanOpenAPIClient,
    HuoshanOpenAPIConfig,
    HuoshanOpenAPIError,
)
from backend.app.cloud.service.resource.huoshan.config import (
    ICL_RESOURCE_ID_V2,
    get_public_voice,
    get_voice_name,
    get_voice_project_for_speaker,
)
from backend.app.cloud.service.resource.huoshan.prompt import build_script_messages
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.app.cloud.service.resource.huoshan.tts.tts_v3 import tts_v3_service
from backend.app.cloud.service.resource.script_service import script_service
from backend.app.cloud.service.resource.song_service import song_service
from backend.app.cloud.service.toy_service import toy_service
from backend.common.exception import errors
from backend.common.log import log
from backend.common.providers.ali_oss import oss_client
from backend.common.providers.doubao import DEFAULT_DOUBAO_LITE_MODEL, doubao_provider
from backend.core.conf import settings
from backend.database.db import async_db_session
from backend.database.redis import redis_client
from backend.utils.timezone import timezone

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

STORY_AUDIO_FORMAT = 'mp3'
STORY_TASK_TTL_SECONDS = 900
STORY_TASK_STATUS_PROCESSING = 1
STORY_TASK_STATUS_COMPLETED = 2
STORY_TASK_STATUS_FAILED = 3


class HuoshanVoiceService:
    """火山声音、玩偶剧本和故事合成服务。"""

    # Redis 任务缓存前缀。
    STORY_SYNTHESIS_TASK_CACHE_PREFIX = 'fba:huoshan:story:synthesis'
    STORY_SCRIPT_TASK_CACHE_PREFIX = 'fba:huoshan:story:script'

    # 所有场景共用的流式台词解析规则。
    TOY_STORY_SCRIPT_MARKER_RE = re.compile(r'\[(\d+)\]')
    TOY_STORY_SCRIPT_LINE_RE = re.compile(r'^\[(\d+)\](.*)$')
    TOY_STORY_SCRIPT_TEXT_PREFIX_RE = re.compile(r'^(?:[\(（][^()\n（）]{1,20}[\)）][\s:：,，、-]*)+')
    TOY_STORY_SCRIPT_QUOTE_CHARS = '"\'“”‘’'

    # 运行中的异步任务只保存在当前进程内，结果统一写入 Redis。
    def __init__(self) -> None:
        self._story_synthesis_tasks: dict[str, asyncio.Task[HuoshanStorySynthesisResult]] = {}
        self._toy_story_script_tasks: dict[str, asyncio.Task[HuoshanToyStoryScriptResult]] = {}

    async def list_clone_voice_statuses(self, obj: HuoshanVoiceListParam) -> list[HuoshanVoiceStatus]:
        """分页查询克隆声音，补全本地别名及资源信息。"""
        query = obj.model_copy(deep=True)
        if query.page_size is None:
            query.page_size = 100
        if query.page_number is None:
            query.page_number = 1
        if query.state is None:
            query.state = 'Success'

        result = await self._list_clone_voice_status_page(query)
        return [self._attach_voice_alias(status) for status in result.statuses]

    async def submit_toy_story_script(
            self,
            *,
            db: AsyncSession,
            obj: HuoshanToyStoryScriptParam,
            device_did: str | None = None,
    ) -> HuoshanToyStoryScriptResult:
        """校验设备额度和玩偶声音，保存角色快照后启动生成任务。"""
        baby_id = None
        billing_user_id = None
        if device_did is not None:
            billing_user_id = await quota_service.story_billing_user(db, device_did)
            baby = await baby_service.get_by_device_did(db=db, did=device_did)
            if baby is None:
                raise errors.RequestError(msg='当前设备未绑定宝宝')
            baby_id = int(baby.id)

        toys = await toy_service.get_toys_by_ids(db=db, toy_ids=obj.toy_ids)
        toy_infos: list[HuoshanToyStoryToyInfo] = []
        invalid_toys: list[str] = []
        for toy in toys:
            speaker = str(toy.voice_id or '').strip()
            if not speaker:
                invalid_toys.append(f'{int(toy.id)}:{str(toy.name or "").strip() or "未命名"}')
                continue
            toy_infos.append(
                HuoshanToyStoryToyInfo(
                    toy_id=int(toy.id),
                    name=str(toy.name or '').strip(),
                    summary=str(toy.summary or '').strip(),
                    system_prompt=str(toy.system_prompt or '').strip(),
                    speaker=speaker,
                    resource_id=str(toy.resource_id or '').strip() or None,
                    voice_name=str(toy.voice_name or get_voice_name(speaker) or '').strip(),
                    speech_rate=toy.speech_rate,
                    loudness_rate=toy.loudness_rate,
                )
            )

        if invalid_toys:
            raise errors.RequestError(msg=f'玩偶必须配置 voice_id 才能播放故事：{", ".join(invalid_toys)}')

        task_result = HuoshanToyStoryScriptResult(
            task_id=uuid.uuid4().hex,
            toy_ids=list(obj.toy_ids),
            scene=obj.scene,
            text=obj.text,
            model=DEFAULT_DOUBAO_LITE_MODEL,
            toys=toy_infos,
            lines=[],
            baby_id=baby_id,
            device_did=device_did,
            billing_user_id=billing_user_id,
            is_completed=False,
            task_status=STORY_TASK_STATUS_PROCESSING,
            error_message=None,
        )
        await self._save_toy_story_script_task_result(task_result)
        self._start_toy_story_script_processing(task_result.task_id)
        log.info(
            f'火山引擎玩偶故事剧本生成任务已提交：task_id={task_result.task_id}, '
            f'scene={task_result.scene}, toy_ids={task_result.toy_ids}, text={task_result.text!r}, baby_id={baby_id}'
        )
        return task_result

    @classmethod
    async def get_toy_story_script(cls, task_id: str) -> HuoshanToyStoryScriptResult:
        """读取当前缓存结构，不在查询或保存时重复拆分已解析的台词。"""
        try:
            payload_raw = await redis_client.get(f'{cls.STORY_SCRIPT_TASK_CACHE_PREFIX}:{task_id}')
        except Exception as exc:
            raise errors.GatewayError(msg='火山玩偶故事剧本任务结果读取失败') from exc

        if not payload_raw:
            raise errors.NotFoundError(msg=f'火山玩偶故事剧本任务不存在，task_id={task_id}')

        result = HuoshanToyStoryScriptResult.model_validate_json(payload_raw)
        pending_lines = [line for line in result.lines if line.tts_token and not line.tts_status]
        if pending_lines:
            try:
                statuses = await redis_client.mget([
                    cls._story_line_tts_key(task_id, line.tts_token) for line in pending_lines
                ])
            except Exception as exc:
                raise errors.GatewayError(msg='火山玩偶故事台词语音状态读取失败') from exc
            for line, status in zip(pending_lines, statuses, strict=True):
                line.tts_status = bool(status)
        return result

    @classmethod
    def _story_line_tts_key(cls, task_id: str, token: str) -> str:
        return f'{cls.STORY_SCRIPT_TASK_CACHE_PREFIX}:{task_id}:tts:{token}'

    async def submit_tts_task(self, *, task_id: str, token: str) -> None:
        """按台词令牌提交合成，提交成功后才标记已提交。"""
        result = await self.get_toy_story_script(task_id=task_id)
        toy_map = {toy.toy_id: toy for toy in result.toys}
        for line in result.lines:
            request_id = str(line.tts_token or '').strip()
            if not request_id:
                raise errors.GatewayError(
                    msg=f'玩偶故事剧本台词缺少 tts_token，task_id={result.task_id}，toy_id={line.toy_id}'
                )
            if request_id != token:
                continue

            toy = toy_map.get(line.toy_id)
            if toy is None:
                raise errors.GatewayError(msg=f'缺少玩偶信息，toy_id={line.toy_id}')

            if line.tts_status:
                return

            obj = HuoshanStreamTTSParam(
                text=line.text,
                speaker=toy.speaker,
                resource_id=toy.resource_id,
                speech_rate=toy.speech_rate or 0,
                loudness_rate=toy.loudness_rate or 0,
            )
            await tts_v3_service.query(obj=obj, request_id=request_id)
            # 单独保存语音状态，避免覆盖文本流写入的新台词或任务完成状态。
            await redis_client.set(
                self._story_line_tts_key(task_id, token), '1', ex=STORY_TASK_TTL_SECONDS,
            )
            return
        raise errors.NotFoundError(msg='故事剧本中不存在该语音令牌')

    async def synthesize_story(
            self,
            *,
            db: AsyncSession,
            obj: HuoshanStorySynthesisParam,
    ) -> HuoshanStorySynthesisResult:
        """校验声音与项目凭证，创建本地任务；实际合成在后台执行。"""
        speaker = obj.speaker
        project = get_voice_project_for_speaker(speaker)
        if not project.api_key:
            raise errors.ServerError(msg=f'火山 TTS 3.0 项目未配置 API Key：project={project.name}')
        bgm_song = None
        if obj.bgm_song_id is not None:
            bgm_song = await song_service.get_song(db=db, pk=obj.bgm_song_id)
            if not str(bgm_song.play_url or '').strip():
                raise errors.RequestError(msg='背景音乐播放地址为空')
        public_voice = get_public_voice(speaker)
        voice_status = None if public_voice else await self._get_voice_status(speaker=speaker)
        result = HuoshanStorySynthesisResult(
            task_id=uuid.uuid4().hex,
            speaker=speaker,
            speaker_alias=voice_status.speaker_alias if voice_status else public_voice.name,
            speaker_state=voice_status.state if voice_status else None,
            audio_format=STORY_AUDIO_FORMAT,
            bgm=(HuoshanStoryBgmInfo(
                song_id=bgm_song.id,
                title=bgm_song.title,
                play_url=str(bgm_song.play_url or '').strip(),
                artist=bgm_song.artist,
                duration=bgm_song.duration,
            ) if bgm_song is not None else None),
            bgm_volume=obj.bgm_volume if bgm_song is not None else 0,
            speech_rate=obj.speech_rate,
            loudness_rate=obj.loudness_rate,
            is_completed=False,
            task_status=STORY_TASK_STATUS_PROCESSING,
        )
        await self._save_story_synthesis_task_result(result)
        self._start_story_synthesis_processing(result.task_id, obj.model_copy(deep=True))
        return result

    async def get_story_synthesis(self, *, task_id: str) -> HuoshanStorySynthesisResult:
        """读取本地故事合成任务结果，完成后 download_url 为可用音频地址。"""
        try:
            payload = await redis_client.get(f'{self.STORY_SYNTHESIS_TASK_CACHE_PREFIX}:{task_id}')
        except Exception as exc:
            raise errors.GatewayError(msg='故事合成任务结果读取失败') from exc
        if not payload:
            raise errors.NotFoundError(msg=f'故事合成任务不存在，task_id={task_id}')
        return HuoshanStorySynthesisResult.model_validate_json(payload)

    async def _list_clone_voice_status_page(self, obj: HuoshanVoiceListParam) -> HuoshanVoiceListResult:
        if obj.speaker_id and (not obj.project_name or obj.project_name == 'default'):
            obj = obj.model_copy(update={'project_name': get_voice_project_for_speaker(obj.speaker_id).name}, deep=True)

        client = self._create_openapi_client()
        payload = obj.model_dump(exclude_none=True)

        try:
            data = await client.batch_list_mega_tts_train_status(payload)
        except HuoshanOpenAPIError as exc:
            self._raise_api_error(exc)
        finally:
            await client.close()

        return HuoshanVoiceListResult.model_validate(data.get('result') or {})

    async def _get_voice_status(self, *, speaker: str) -> HuoshanVoiceStatus:
        project_name = get_voice_project_for_speaker(speaker).name
        result = await self._list_clone_voice_status_page(
            HuoshanVoiceListParam(project_name=project_name, speaker_ids=[speaker], state=None, page_size=10)
        )
        for status in result.statuses:
            if status.speaker_id == speaker:
                if status.state not in ('Success', 'Active'):
                    raise errors.RequestError(msg=f'克隆声音当前不可用，状态={status.state}')
                return self._attach_voice_alias(status)
        raise errors.NotFoundError(msg='克隆声音不存在')

    @staticmethod
    def _attach_voice_alias(status: HuoshanVoiceStatus) -> HuoshanVoiceStatus:
        update_data: dict[str, str] = {}

        if not str(status.speaker_alias or '').strip():
            speaker_alias = get_voice_name(status.speaker_id)
            if speaker_alias is not None:
                update_data['speaker_alias'] = speaker_alias

        resource_id = next((
            detail.resource_id.strip() for detail in status.model_type_details
            if detail.resource_id and detail.resource_id.strip()
        ), ICL_RESOURCE_ID_V2)
        if resource_id and resource_id != str(status.resource_id or '').strip():
            update_data['resource_id'] = resource_id

        if not update_data:
            return status
        return status.model_copy(update=update_data, deep=True)

    async def _process_toy_story_script(
            self,
            task_id: str,
    ) -> HuoshanToyStoryScriptResult:
        """消费模型文本流，逐行创建音频令牌；完整生成并结算后标记完成。"""
        result = await self.get_toy_story_script(task_id)
        allowed_toy_ids = set(result.toy_ids)
        toy_map = {toy.toy_id: toy for toy in result.toys}
        buffer = ''
        lines = list(result.lines)

        async def _process_line(_line: HuoshanToyStoryScriptLine) -> None:
            toy = toy_map.get(_line.toy_id)
            if toy is None:
                raise errors.GatewayError(msg=f'缺少玩偶信息，toy_id={_line.toy_id}')
            request_id = await tts_cache.create_new_request()
            lines.append(_line.model_copy(update={'tts_token': request_id}, deep=True))

        try:
            messages = build_script_messages(scene=result.scene, toys=result.toys, text=result.text)
            async for chunk in doubao_provider.stream_chat(
                    messages,
                    model_name=result.model,
                    reasoning_effort='minimal',
                    temperature=0.8,
            ):
                buffer += chunk
                raw_lines, buffer = self._split_toy_story_script_buffer(buffer)
                parsed_lines = self._parse_toy_story_script_lines(raw_lines, toy_ids=allowed_toy_ids)
                if not parsed_lines:
                    continue
                for parsed_line in parsed_lines:
                    await _process_line(parsed_line)
                result = result.model_copy(update={'lines': list(lines)}, deep=True)
                await self._save_toy_story_script_task_result(result)

            trailing_line = self._parse_toy_story_script_line(buffer, toy_ids=allowed_toy_ids)
            if trailing_line is not None:
                await _process_line(trailing_line)
                result = result.model_copy(update={'lines': list(lines)}, deep=True)
                await self._save_toy_story_script_task_result(result)

            if not lines:
                raise errors.GatewayError(msg='故事剧本生成未返回有效台词')
            # 扣费成功后才可对外标记完成；失败时仍保留已生成的台词。
            await self._record_completed_toy_story_usage(result)
            result = result.model_copy(update={
                'is_completed': True,
                'task_status': STORY_TASK_STATUS_COMPLETED,
                'error_message': None,
            }, deep=True)
            await self._save_toy_story_script_task_result(result)
            asyncio.create_task(
                self._save_toy_story_script(task_id=task_id),
                name=f'huoshan-story-script-save-{task_id}',
            )
            log.info(
                f'火山玩偶场景对话生成完成：task_id={task_id}，scene={result.scene}，toy_ids={result.toy_ids}，'
                f'text={result.text!r}'
            )
            return result
        except asyncio.CancelledError:
            log.warning(f'火山玩偶故事剧本生成任务已取消：task_id={task_id}')
            result = result.model_copy(update={
                'is_completed': False,
                'task_status': STORY_TASK_STATUS_FAILED,
                'error_message': '任务已取消',
            }, deep=True)
            await self._save_toy_story_script_task_result(result)
            raise
        except Exception as exc:
            log.opt(exception=True).error('玩偶故事剧本生成失败，task_id={}', task_id)
            result = result.model_copy(update={
                'is_completed': False,
                'task_status': STORY_TASK_STATUS_FAILED,
                'error_message': getattr(exc, 'msg', None) or str(exc),
            }, deep=True)
            await self._save_toy_story_script_task_result(result)
            return result

    async def _save_toy_story_script(
            self,
            *,
            task_id: str,
    ) -> None:
        """先完成音频构建和上传，再使用短事务保存平台剧本。"""
        try:
            result = await self.get_toy_story_script(task_id)
            content, play_url = await script_audio_builder.build(result)
            async with async_db_session.begin() as db:
                script = await script_service.create_script(db=db, obj=CreateScriptParam(
                    album_id=None, title=result.text[:256], summary=result.text, cover_url=None,
                    author='AI', resource_type=ScriptResourceType.NORMAL, content_types=[1],
                    scene=result.scene,
                    toy_ids=result.toy_ids,
                    content=content, play_url=play_url, duration=script_audio_builder.get_content_duration(content),
                    baby_id=result.baby_id, status=0, remark=result.text,
                ))
                script_id = script.id
            log.info('玩偶故事剧本已保存，task_id={}，script_id={}', task_id, script_id)
        except Exception as ex:
            log.opt(exception=True).error('玩偶故事剧本保存失败，task_id={}，ex={}', task_id, ex)

    @staticmethod
    async def _record_completed_toy_story_usage(result: HuoshanToyStoryScriptResult) -> None:
        if result.device_did is None:
            return

        if result.billing_user_id is None:
            raise errors.RequestError(msg='故事任务缺少提交时的额度账户')
        async with async_db_session.begin() as db:
            await quota_service.settle_story(db, result.billing_user_id, result.device_did, result.task_id, {
                'asr_seconds': 0,
                'asr_characters': len(result.text),
                'tts_characters': sum(len(line.text) for line in result.lines),
            })

    @classmethod
    def _split_toy_story_script_buffer(cls, buffer: str) -> tuple[list[str], str]:
        """提取流中完整的台词行，保留尚未结束的尾部，兼容无换行的角色切换。"""
        normalized = str(buffer or '').replace('\r\n', '\n').replace('\r', '\n')
        if not normalized:
            return [], ''

        complete_lines: list[str] = []
        cursor = 0

        while True:
            current_match = cls.TOY_STORY_SCRIPT_MARKER_RE.search(normalized, cursor)
            if current_match is None:
                return complete_lines, normalized[cursor:]

            start = current_match.start()
            prefix = normalized[cursor:start]
            if prefix.strip():
                raise errors.GatewayError(msg=f'故事剧本生成返回的内容无效：{prefix.strip()}')

            next_match = cls.TOY_STORY_SCRIPT_MARKER_RE.search(normalized, start + 1)
            next_marker_pos = next_match.start() if next_match is not None else -1
            newline_pos = normalized.find('\n', start)

            delimiter_positions = [position for position in (next_marker_pos, newline_pos) if position != -1]
            if not delimiter_positions:
                return complete_lines, normalized[start:]

            end = min(delimiter_positions)
            complete_lines.append(normalized[start:end])

            if end == newline_pos:
                cursor = newline_pos + 1
            else:
                cursor = end

    @classmethod
    def _parse_toy_story_script_lines(
            cls,
            lines: list[str],
            *,
            toy_ids: set[int],
    ) -> list[HuoshanToyStoryScriptLine]:
        parsed_lines: list[HuoshanToyStoryScriptLine] = []
        for line in lines:
            parsed_line = cls._parse_toy_story_script_line(line, toy_ids=toy_ids, allow_empty_text=True)
            if parsed_line is not None:
                parsed_lines.append(parsed_line)
        return parsed_lines

    @classmethod
    def _parse_toy_story_script_line(
            cls,
            line: str,
            *,
            toy_ids: set[int],
            allow_empty_text: bool = False,
    ) -> HuoshanToyStoryScriptLine | None:
        normalized = str(line or '').strip()
        if not normalized:
            return None

        match = cls.TOY_STORY_SCRIPT_LINE_RE.match(normalized)
        if match is None:
            raise errors.GatewayError(msg=f'故事剧本生成返回的台词格式无效：{normalized}')

        toy_id = int(match.group(1))
        if toy_id not in toy_ids:
            raise errors.GatewayError(msg=f'故事剧本生成返回了未请求的玩偶 ID：{toy_id}')

        text = cls._sanitize_toy_story_script_text(match.group(2))
        if not text:
            if allow_empty_text:
                return None
            raise errors.GatewayError(msg=f'故事剧本生成返回了空台词：{normalized}')

        return HuoshanToyStoryScriptLine(toy_id=toy_id, text=text)

    @classmethod
    def _sanitize_toy_story_script_text(cls, text: object) -> str:
        normalized = str(text or '').strip()
        if not normalized:
            return ''

        normalized = cls.TOY_STORY_SCRIPT_TEXT_PREFIX_RE.sub('', normalized).strip()
        if len(normalized) >= 2:
            if normalized[0] in cls.TOY_STORY_SCRIPT_QUOTE_CHARS and normalized[-1] in cls.TOY_STORY_SCRIPT_QUOTE_CHARS:
                normalized = normalized[1:-1].strip()
        return normalized

    @classmethod
    async def _save_toy_story_script_task_result(cls, result: HuoshanToyStoryScriptResult) -> None:
        """原样保存已解析的台词及 TTS 标识，内部计费字段只写缓存、不返回接口。"""
        try:
            payload = result.model_dump()
            payload['device_did'] = result.device_did
            payload['billing_user_id'] = result.billing_user_id
            await redis_client.set(
                f'{cls.STORY_SCRIPT_TASK_CACHE_PREFIX}:{result.task_id}',
                json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                ex=STORY_TASK_TTL_SECONDS,
            )
        except Exception as exc:
            raise errors.GatewayError(msg='火山玩偶故事剧本任务结果保存失败') from exc

    async def _process_story_synthesis(
            self, task_id: str, obj: HuoshanStorySynthesisParam,
    ) -> HuoshanStorySynthesisResult:
        """使用 TTS V3 获取完整音频，完成混音和上传后保存最终结果。"""
        result = await self.get_story_synthesis(task_id=task_id)
        try:
            audio = await tts_v3_service.synthesize(HuoshanStreamTTSParam(
                text=obj.story_content, speaker=obj.speaker,
                speech_rate=obj.speech_rate, loudness_rate=obj.loudness_rate,
            ))
            result = await self._finalize_story_synthesis(current_result=result, speech_audio=audio)
        except asyncio.CancelledError:
            result = result.model_copy(update={
                'is_completed': False,
                'task_status': STORY_TASK_STATUS_FAILED,
                'error_message': '任务已取消',
            }, deep=True)
            await self._save_story_synthesis_task_result(result)
            raise
        except Exception as exc:
            log.opt(exception=True).error('故事合成处理失败，task_id={}', task_id)
            result = result.model_copy(update={
                'is_completed': False,
                'task_status': STORY_TASK_STATUS_FAILED,
                'error_message': getattr(exc, 'msg', None) or str(exc),
            }, deep=True)
        await self._save_story_synthesis_task_result(result)
        return result

    async def _finalize_story_synthesis(
            self,
            *,
            current_result: HuoshanStorySynthesisResult,
            speech_audio: bytes,
    ) -> HuoshanStorySynthesisResult:
        """上传前按需混入背景音乐，上传成功后才标记任务完成。"""
        task_id = current_result.task_id
        if not speech_audio:
            raise errors.GatewayError(msg='故事合成未返回音频数据')
        output_audio = speech_audio
        if current_result.bgm is not None:
            output_audio = await self._mix_story_audio(
                speech_audio=speech_audio,
                bgm_play_url=current_result.bgm.play_url,
                bgm_volume=current_result.bgm_volume,
            )
        date_path = timezone.now().strftime('%Y%m%d')
        oss_key = f'cloud/huoshan/{date_path}/icl-{task_id}.{STORY_AUDIO_FORMAT}'
        download_url = await oss_client.upload_bytes(key=oss_key, data=output_audio)
        if not download_url:
            raise errors.GatewayError(msg='故事音频上传 OSS 失败', data={'task_id': task_id, 'oss_key': oss_key})
        return current_result.model_copy(update={
            'task_status': STORY_TASK_STATUS_COMPLETED,
            'is_completed': True,
            'oss_key': oss_key,
            'download_url': download_url,
            'error_message': None,
        }, deep=True)

    @staticmethod
    async def _mix_story_audio(
            *,
            speech_audio: bytes,
            bgm_play_url: str,
            bgm_volume: int,
    ) -> bytes:
        with TemporaryDirectory(prefix='huoshan_story_') as temp_dir:
            speech_path = Path(temp_dir) / f'speech.{STORY_AUDIO_FORMAT}'
            output_path = Path(temp_dir) / f'mixed.{STORY_AUDIO_FORMAT}'
            speech_path.write_bytes(speech_audio)
            await asyncio.to_thread(
                mix_audio_with_bgm,
                speech_path,
                bgm_play_url,
                output_path,
                bgm_volume=max(0.0, min(float(bgm_volume) / 100.0, 1.0)),
            )
            return output_path.read_bytes()

    @classmethod
    async def _save_story_synthesis_task_result(cls, result: HuoshanStorySynthesisResult) -> None:
        """保存任务快照，API 查询不再请求上游任务状态。"""
        try:
            await redis_client.set(
                f'{cls.STORY_SYNTHESIS_TASK_CACHE_PREFIX}:{result.task_id}',
                result.model_dump_json(),
                ex=STORY_TASK_TTL_SECONDS,
            )
        except Exception as exc:
            raise errors.GatewayError(msg='火山故事任务结果保存失败') from exc

    def _start_toy_story_script_processing(self, task_id: str) -> None:
        current_task = self._toy_story_script_tasks.get(task_id)
        if current_task is not None and not current_task.done():
            return

        task = asyncio.create_task(
            self._process_toy_story_script(task_id),
            name=f'huoshan-story-script-{task_id}',
        )
        self._toy_story_script_tasks[task_id] = task

        def _cleanup(done_task: asyncio.Task[HuoshanToyStoryScriptResult]) -> None:
            if self._toy_story_script_tasks.get(task_id) is done_task:
                self._toy_story_script_tasks.pop(task_id, None)
            if not done_task.cancelled() and done_task.exception() is not None:
                log.opt(exception=done_task.exception()).error('剧本生成后台任务异常，task_id={}', task_id)

        task.add_done_callback(_cleanup)

    def _start_story_synthesis_processing(self, task_id: str, obj: HuoshanStorySynthesisParam) -> None:
        current_task = self._story_synthesis_tasks.get(task_id)
        if current_task is not None and not current_task.done():
            return
        task = asyncio.create_task(
            self._process_story_synthesis(task_id, obj),
            name=f'huoshan-story-synthesis-{task_id}',
        )
        self._story_synthesis_tasks[task_id] = task

        def _cleanup(done_task: asyncio.Task[HuoshanStorySynthesisResult]) -> None:
            if self._story_synthesis_tasks.get(task_id) is done_task:
                self._story_synthesis_tasks.pop(task_id, None)
            if not done_task.cancelled() and done_task.exception() is not None:
                log.opt(exception=done_task.exception()).error('故事合成后台任务异常，task_id={}', task_id)

        task.add_done_callback(_cleanup)

    @staticmethod
    def _create_openapi_client() -> HuoshanOpenAPIClient:
        return HuoshanOpenAPIClient(HuoshanOpenAPIConfig(
            access_key=settings.BYTES_OPENAPI_ACCESS_KEY.strip(),
            secret_key=settings.BYTES_OPENAPI_SECRET_KEY.strip(),
            host=settings.BYTES_OPENAPI_HOST.strip(),
            region=settings.BYTES_OPENAPI_REGION.strip(),
            timeout=settings.BYTES_OPENAPI_TIMEOUT_SECONDS,
        ))

    @staticmethod
    def _raise_api_error(exc: HuoshanOpenAPIError) -> NoReturn:
        """将声音管理接口的错误转换为应用异常，保留上游请求标识。"""
        data = {'status_code': exc.status_code, 'code': exc.code, 'request_id': exc.request_id, 'payload': exc.payload}
        status_code = exc.status_code
        log.error(f'火山接口调用失败：{exc}；data={data}')

        if status_code == 404:
            raise errors.NotFoundError(msg=exc.message, data=data) from exc
        if status_code == 409:
            raise errors.ConflictError(msg=exc.message, data=data) from exc
        if 400 <= status_code < 500:
            raise errors.RequestError(code=status_code, msg=exc.message, data=data) from exc
        raise errors.GatewayError(msg=exc.message, data=data) from exc


huoshan_voice_service = HuoshanVoiceService()
