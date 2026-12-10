# -*- coding: UTF-8 -*-
"""火山旧版长文本 TTS 服务：submit 提交、query 轮询、下载完整 MP3。"""

import asyncio
import uuid

from typing import Any

import httpx

from backend.app.cloud.schema.resource.huoshan import HuoshanStreamTTSParam, HuoshanStreamTTSResult
from backend.app.cloud.service.resource.huoshan.config import (
    ICL_RESOURCE_ID_V2,
    TTS_RESOURCE_ID_V1,
    TTS_RESOURCE_ID_V2,
    VoiceProject,
    get_public_voice,
    get_voice_project_for_speaker,
)
from backend.app.cloud.service.resource.huoshan.tts.tts_cache import tts_cache
from backend.common.exception import errors
from backend.common.log import log


class TTSV0Service:
    """沿用历史长文本接口，支持直接合成或提交任务后通过公共音频接口读取。"""

    SUBMIT_URL = 'https://openspeech.bytedance.com/api/v3/tts/submit'
    QUERY_URL = 'https://openspeech.bytedance.com/api/v3/tts/query'
    QUERY_INTERVAL_SECONDS = 2.0
    SYNTHESIS_TIMEOUT_SECONDS = 900.0

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def submit(self, obj: HuoshanStreamTTSParam) -> HuoshanStreamTTSResult:
        """校验参数后启动后台合成，立即返回公共音频缓存的 request_id。"""
        self._resolve_project(obj)
        request_id = await tts_cache.create_new_request()
        task = asyncio.create_task(
            self._run_task(obj.model_copy(deep=True), request_id=request_id),
            name=f'tts-v0:{request_id}',
        )
        self._tasks[request_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(request_id, None))
        return HuoshanStreamTTSResult(request_id=request_id)

    @staticmethod
    def _resolve_project(obj: HuoshanStreamTTSParam) -> VoiceProject:
        """在创建任务前检查文本和项目凭证，配置错误直接反馈给提交方。"""
        speaker = obj.speaker.strip()
        if not speaker or not obj.text.strip():
            raise errors.RequestError(msg='说话人 ID 和语音合成文本不能为空')
        project = get_voice_project_for_speaker(speaker)
        if not project.app_id or not project.access_token:
            raise errors.ServerError(msg=f'火山长文本 TTS 项目未配置 App ID 或 Token：project={project.name}')
        return project

    async def _run_task(self, obj: HuoshanStreamTTSParam, *, request_id: str) -> None:
        """将成功合成的完整 MP3 写入缓存；失败时清理并唤醒音频读取方。"""
        try:
            audio = await self.synthesize(obj)
            await tts_cache.append_audio_delta(audio, request_id=request_id)
            await tts_cache.finish_request(request_id=request_id)
        except asyncio.CancelledError:
            await tts_cache.discard_request(request_id=request_id)
            raise
        except Exception:
            log.opt(exception=True).error('火山长文本 TTS 后台任务失败：request_id={}', request_id)
            await tts_cache.discard_request(request_id=request_id)

    async def synthesize(self, obj: HuoshanStreamTTSParam) -> bytes:
        """按音色选择项目凭证，等待长文本任务完成并下载 MP3；失败时抛出异常。"""
        project = self._resolve_project(obj)
        speaker = obj.speaker.strip()

        public_voice = get_public_voice(speaker)
        resource_id = (obj.resource_id or '').strip() or (
            public_voice.resource_id if public_voice else None
        ) or ICL_RESOURCE_ID_V2
        # 公共声音的历史查询接口使用独立的服务资源 ID，复刻声音沿用提交资源 ID。
        query_resource_id = (
            'volc.service_type.10029' if resource_id in (TTS_RESOURCE_ID_V1, TTS_RESOURCE_ID_V2) else resource_id
        )
        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/json; charset=utf-8',
            'X-Api-App-Id': project.app_id,
            'X-Api-Access-Key': project.access_token,
            'X-Api-Resource-Id': resource_id,
        }
        task_id: str | None = None
        try:
            # 限制整个合成流程的耗时，单次 HTTP 超时不能替代轮询总超时。
            async with asyncio.timeout(self.SYNTHESIS_TIMEOUT_SECONDS):
                async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
                    submitted = await self._post_json(
                        client, url=self.SUBMIT_URL, headers=headers, payload=self._build_payload(obj, speaker=speaker),
                    )
                    task_id = str(submitted.get('task_id') or '').strip()
                    if not task_id:
                        raise errors.GatewayError(msg='火山长文本 TTS submit 未返回 task_id')
                    log.info('火山长文本 TTS 已提交：task_id={}，speaker={}', task_id, speaker)

                    while True:
                        data = await self._post_json(
                            client, url=self.QUERY_URL,
                            headers={**headers, 'X-Api-Resource-Id': query_resource_id},
                            payload={'task_id': task_id},
                        )
                        status = data.get('task_status')
                        if status in (2, '2'):
                            audio_url = str(data.get('audio_url') or '').strip()
                            if not audio_url:
                                raise errors.GatewayError(msg='火山长文本 TTS 已完成但未返回音频地址')
                            break
                        if status not in (0, 1, '0', '1'):
                            raise errors.GatewayError(msg=f'火山长文本 TTS 合成失败，task_status={status}')
                        await asyncio.sleep(self.QUERY_INTERVAL_SECONDS)

                    # 下载地址单独请求，不携带上游合成接口的认证头。
                    response = await client.get(audio_url, follow_redirects=True)
                    response.raise_for_status()
                    if not response.content:
                        raise errors.GatewayError(msg='火山长文本 TTS 返回空音频')
                    return response.content
        except TimeoutError as exc:
            log.warning('火山长文本 TTS 合成超时：task_id={}，speaker={}', task_id, speaker)
            raise errors.GatewayError(msg='火山长文本 TTS 合成超时') from exc
        except httpx.HTTPError as exc:
            log.opt(exception=True).error('火山长文本 TTS 网络请求失败：task_id={}，speaker={}', task_id, speaker)
            raise errors.GatewayError(msg='火山长文本 TTS 网络请求失败') from exc
        except Exception:
            log.opt(exception=True).error('火山长文本 TTS 合成失败：task_id={}，speaker={}', task_id, speaker)
            raise

    @staticmethod
    def _build_payload(obj: HuoshanStreamTTSParam, *, speaker: str) -> dict[str, Any]:
        """保持旧客户端的长文本请求结构，语速和音量使用百分比调整值。"""
        return {
            'user': {'uid': uuid.uuid4().hex},
            'unique_id': uuid.uuid4().hex,
            'namespace': 'BidirectionalTTS',
            'req_params': {
                'text': obj.text.replace('\r\n', ' ').replace('\n', ' ').replace('\r', ' '),
                'speaker': speaker,
                'audio_params': {
                    'format': 'mp3', 'sample_rate': 24000,
                    'speech_rate': obj.speech_rate, 'loudness_rate': obj.loudness_rate,
                    'enable_timestamp': False,
                },
            },
        }

    @staticmethod
    async def _post_json(
            client: httpx.AsyncClient, *, url: str, headers: dict[str, str], payload: dict[str, Any],
    ) -> dict[str, Any]:
        """校验 HTTP 和业务状态，返回 data；请求标识用于定位上游错误。"""
        response = await client.post(url, headers={**headers, 'X-Api-Request-Id': uuid.uuid4().hex}, json=payload)
        response.raise_for_status()
        try:
            result = response.json()
        except ValueError as exc:
            raise errors.GatewayError(msg='火山长文本 TTS 返回无效 JSON') from exc
        if not isinstance(result, dict):
            raise errors.GatewayError(msg='火山长文本 TTS 返回无效响应')
        if result.get('code') not in (0, 20000000, '0', '20000000'):
            raise errors.GatewayError(msg=(
                f'火山长文本 TTS 请求失败：code={result.get("code")}，message={result.get("message", "")}，'
                f'request_id={response.headers.get("X-Tt-Logid", "")}'
            ))
        data = result.get('data')
        if not isinstance(data, dict):
            raise errors.GatewayError(msg='火山长文本 TTS 返回无效 data')
        return data


tts_v0_service = TTSV0Service()
