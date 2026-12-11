"""Seedance 参数约束、SDK 请求、任务快照、API 和脚本轮询回归。"""

import asyncio
import base64
import json

from unittest.mock import AsyncMock

import httpx
import pytest

from fastapi import FastAPI
from pydantic import ValidationError

from backend.app.cloud.api.v1.resource import seedance as api
from backend.app.cloud.service.resource.providers.storage import StorageService
from backend.app.cloud.service.resource.huoshan.seedance.schemas import (
    SeedanceCreateTaskParam,
    SeedanceCreateTaskResult,
    SeedanceTaskResult,
)
from backend.app.cloud.service.resource.huoshan.seedance.service import SeedanceService
from backend.common.exception import errors
from backend.core.conf import settings

PROMPT = {'type': 'text', 'text': '  小狐狸追逐蝴蝶  '}
IMAGE = {'type': 'image_url', 'image_url': {'url': 'https://example.com/fox.png'}, 'role': 'reference_image'}
VIDEO = {'type': 'video_url', 'video_url': {'url': 'asset://asset-video'}, 'role': 'reference_video'}
AUDIO = {'type': 'audio_url', 'audio_url': {'url': 'https://example.com/voice.mp3'}, 'role': 'reference_audio'}
DRAFT = {'type': 'draft_task', 'draft_task': {'id': 'draft-task'}}


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, 'DOUBAO_API_KEY', ' test-key ')
    monkeypatch.setattr(settings, 'DOUBAO_BASE_URL', 'https://ark.example/api/v3/')
    monkeypatch.setattr(settings, 'SEEDANCE_MODEL', 'doubao-seedance-2-5-260628')


@pytest.mark.parametrize('options', [
    {}, {'duration': 30, 'ratio': '16:9'},
    {'content': [PROMPT, IMAGE, VIDEO, AUDIO], 'omni_reference_task_type': 'reference', 'output_format': 'mov'},
    {'content': [PROMPT, VIDEO], 'omni_reference_task_type': 'edit', 'duration': -1, 'ratio': 'adaptive'},
    {'content': [PROMPT, VIDEO], 'omni_reference_task_type': 'extend', 'duration': 30},
    {'content': [PROMPT, {**IMAGE, 'role': 'first_frame'}], 'ratio': 'adaptive'},
    {'content': [PROMPT, {**IMAGE, 'role': 'first_frame'}, {**IMAGE, 'role': 'last_frame'}]},
    {'content': [PROMPT, {**IMAGE, 'image_url': {'url': 'data:image/png;base64,aW1hZ2U='}}]},
    {'content': [PROMPT, {**AUDIO, 'audio_url': {'url': 'data:audio/mp3;base64,YXVkaW8='}}]},
    {'draft': True}, {'content': [DRAFT], 'resolution': '4k'},
    {'tools': [{'type': 'web_search'}], 'return_last_frame': True, 'callback_url': 'https://example.com/notify'},
    {'model': 'ep-test', 'watermark': False, 'generate_audio': False, 'seed': 0},
])
def test_create_uses_sdk_and_preserves_payload(options):
    captured = []

    def handle(request):
        captured.append(request)
        return httpx.Response(200, json={'id': 'task-created'}, headers={'x-request-id': 'provider-request'})

    obj = SeedanceCreateTaskParam.model_validate({'content': [PROMPT], **options})
    result = asyncio.run(SeedanceService(transport=httpx.MockTransport(handle)).create_task(obj))
    assert result.id == 'task-created' and result.request_id == 'provider-request'
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == 'https://ark.example/api/v3/contents/generations/tasks'
    assert request.headers['authorization'] == 'Bearer test-key'
    payload = json.loads(request.content)
    assert payload == {**obj.model_dump(exclude_none=True), 'model': obj.model or settings.SEEDANCE_MODEL}
    assert result.model == payload['model']
    if obj.draft:
        assert payload['resolution'] == '480p'


@pytest.mark.parametrize('status', ['queued', 'running', 'succeeded', 'failed', 'cancelled', 'expired'])
def test_query_preserves_lifecycle_errors_usage_and_fractional_duration(status):
    body = {
        'id': 'task-123', 'model': settings.SEEDANCE_MODEL, 'status': status,
        'content': {'video_url': 'https://example.com/video.mp4', 'last_frame_url': 'https://example.com/last.jpg'},
        'error': {'code': 'InvalidParameter.TaskTypeMismatch', 'message': '任务类型不匹配'} if status == 'failed' else None,
        'usage': {'completion_tokens': 10, 'total_tokens': 20, 'custom_usage': 3},
        'duration': 12.8, 'draft': False, 'generate_audio': True,
    }

    def handle(request):
        assert request.method == 'GET'
        assert str(request.url) == 'https://ark.example/api/v3/contents/generations/tasks/task-123'
        return httpx.Response(200, json=body, headers={'x-tt-logid': 'query-request'})

    result = asyncio.run(SeedanceService(transport=httpx.MockTransport(handle)).get_task(' task-123 '))
    assert result.status == status and result.duration == 12.8
    assert result.usage['custom_usage'] == 3 and result.request_id == 'query-request'
    if status == 'failed':
        assert result.error.code == 'InvalidParameter.TaskTypeMismatch'


@pytest.mark.parametrize('values', [
    {'content': []}, {'content': [PROMPT], 'duration': 0}, {'content': [PROMPT], 'duration': 3},
    {'content': [PROMPT], 'duration': 31}, {'content': [PROMPT], 'model': '  '},
    {'content': [{'type': 'text', 'text': '   '}]}, {'content': [{'type': 'text', 'video_url': {'url': 'https://e.com/v'}}]},
    {'content': [{**IMAGE, 'text': 'another content'}]}, {'content': [{**IMAGE, 'role': 'reference_video'}, PROMPT]},
    {'content': [PROMPT, {**IMAGE, 'role': 'last_frame'}]},
    {'content': [PROMPT, {**IMAGE, 'role': 'first_frame'}], 'ratio': '16:9'},
    {'content': [PROMPT, {**IMAGE, 'role': 'first_frame'}, VIDEO]},
    {'content': [PROMPT, {**IMAGE, 'role': 'first_frame'}, {**IMAGE, 'role': 'first_frame'}]},
    {'content': [PROMPT], 'omni_reference_task_type': 'edit'},
    {'content': [PROMPT, VIDEO], 'omni_reference_task_type': 'edit', 'duration': 5},
    {'content': [PROMPT, VIDEO], 'omni_reference_task_type': 'extend', 'ratio': '16:9'},
    {'content': [PROMPT], 'omni_reference_task_type': 'reference'},
    {'content': [PROMPT, {**IMAGE, 'image_url': {'url': 'file:///image.png'}}]},
    {'content': [PROMPT, {**IMAGE, 'image_url': {'url': 'asset://'}}]},
    {'content': [PROMPT, {**IMAGE, 'image_url': {'url': 'data:image/png;base64,!!!'}}]},
    {'content': [PROMPT, {**VIDEO, 'video_url': {'url': 'data:video/mp4;base64,aA=='}}]},
    {'content': [PROMPT], 'draft': True, 'resolution': '720p'},
    {'content': [DRAFT]}, {'content': [DRAFT], 'resolution': '720p'},
    {'content': [DRAFT, PROMPT], 'resolution': '1080p'},
    {'content': [DRAFT], 'resolution': '1080p', 'duration': 5},
    {'content': [DRAFT], 'resolution': '1080p', 'generate_audio': False},
    {'content': [DRAFT], 'resolution': '1080p', 'draft': True},
    {'content': [PROMPT], 'tools': [{}]}, {'content': [PROMPT], 'callback_url': 'file:///notify'},
    {'content': [PROMPT] + [IMAGE] * 31}, {'content': [PROMPT] + [VIDEO] * 11},
])
def test_invalid_parameters(values):
    with pytest.raises(ValidationError):
        SeedanceCreateTaskParam.model_validate(values)


@pytest.mark.parametrize('options', [
    {'draft': True}, {'resolution': '1080p'}, {'resolution': '4k'},
    {'content': [PROMPT] + [IMAGE] * 11}, {'content': [PROMPT] + [VIDEO] * 6},
    {'content': [PROMPT] + [AUDIO] * 6}, {'content': [DRAFT], 'resolution': '1080p'},
])
def test_flash_model_restrictions_before_sending(options, monkeypatch):
    monkeypatch.setattr(settings, 'SEEDANCE_MODEL', 'doubao-seedance-2-5-flash-261115')
    obj = SeedanceCreateTaskParam.model_validate({'content': [PROMPT], **options})
    with pytest.raises(errors.RequestError):
        asyncio.run(SeedanceService(transport=httpx.MockTransport(lambda _: pytest.fail('unexpected request'))).create_task(obj))


def test_maximum_standard_references_including_prompt_are_accepted():
    obj = SeedanceCreateTaskParam(content=[PROMPT] + [IMAGE] * 30 + [VIDEO] * 10 + [AUDIO] * 10)
    assert len(obj.content) == 51


@pytest.mark.parametrize('method', ['create', 'get'])
@pytest.mark.parametrize(('status', 'expected'), [
    (400, errors.RequestError), (401, errors.ServerError), (403, errors.ServerError),
    (404, errors.NotFoundError), (429, errors.RequestError), (500, errors.GatewayError), (200, errors.GatewayError),
])
def test_upstream_errors_are_mapped_without_retry(method, status, expected):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(status, json={'error': {'code': 'ProviderError', 'message': 'private detail'}},
                              headers={'x-request-id': 'error-request'})

    service = SeedanceService(transport=httpx.MockTransport(handle))
    with pytest.raises(expected) as caught:
        asyncio.run(service.create_task(SeedanceCreateTaskParam(content=[PROMPT])) if method == 'create'
                    else service.get_task('task-123'))
    assert len(calls) == 1
    assert caught.value.data['upstream_code'] == 'ProviderError'
    assert caught.value.data['request_id'] == 'error-request'
    assert 'private detail' not in str(caught.value)


@pytest.mark.parametrize('kind', ['network', 'timeout', 'invalid-json', 'total-timeout'])
def test_transport_errors(kind, monkeypatch):
    async def handle(request):
        if kind == 'network':
            raise httpx.ConnectError('offline', request=request)
        if kind == 'timeout':
            raise httpx.ReadTimeout('timeout', request=request)
        if kind == 'total-timeout':
            await asyncio.Event().wait()
        return httpx.Response(200, content=b'not json')

    monkeypatch.setattr(SeedanceService, 'TIMEOUT_SECONDS', 0.01)
    with pytest.raises(errors.GatewayError):
        asyncio.run(SeedanceService(transport=httpx.MockTransport(handle)).create_task(SeedanceCreateTaskParam(content=[PROMPT])))


@pytest.mark.parametrize('body', [{}, {'id': ''}, [], {'id': None}])
def test_invalid_create_response(body):
    with pytest.raises(errors.GatewayError):
        asyncio.run(SeedanceService(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))).create_task(
            SeedanceCreateTaskParam(content=[PROMPT]),
        ))


@pytest.mark.parametrize('body', [
    {'id': 'task-1'}, {'id': 'task-1', 'status': 'succeeded'}, {'id': 'task-1', 'status': 'unrecognized'},
])
def test_invalid_query_response(body):
    with pytest.raises(errors.GatewayError):
        asyncio.run(SeedanceService(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))).get_task('task-1'))


def test_api_routes_and_full_registration(monkeypatch):
    def handle(request):
        if request.method == 'POST':
            return httpx.Response(200, json={'id': 'task-api'})
        return httpx.Response(200, json={'id': 'task-api', 'model': settings.SEEDANCE_MODEL, 'status': 'succeeded',
                                       'content': {'video_url': 'https://example.com/video.mp4'}})

    monkeypatch.setattr(api, 'seedance_service', SeedanceService(transport=httpx.MockTransport(handle)))
    app = FastAPI()
    app.include_router(api.router, prefix='/seedance')

    async def run():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test',
        ) as client:
            created = await client.post('/seedance/tasks', json={'content': [PROMPT]})
            assert created.raise_for_status().json()['data']['id'] == 'task-api'
            result = await client.get('/seedance/tasks/task-api')
            assert result.raise_for_status().json()['data']['content']['video_url'] == 'https://example.com/video.mp4'
            assert (await client.post('/seedance/tasks', json={'content': []})).status_code == 422

    asyncio.run(run())
    from backend.app.cloud.api.router import v1
    full_app = FastAPI()
    full_app.include_router(v1)
    paths = full_app.openapi()['paths']
    prefix = settings.FASTAPI_API_V1_PATH + '/resource/huoshan/seedance'
    assert 'post' in paths[prefix + '/tasks']
    assert 'get' in paths[prefix + '/tasks/{task_id}']


def test_upload_image_uses_storage_service_and_returns_cdn_url(monkeypatch):
    captured = {}

    class FakeStorage:
        async def upload_bytes(self, **kwargs):
            captured.update(kwargs)
            return 'https://media.example/fba/png/user/asset.png'

    monkeypatch.setattr(api, 'StorageService', FakeStorage)
    app = FastAPI()
    app.include_router(api.router, prefix='/seedance')
    async def run():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test',
        ) as client:
            response = await client.post(
                '/seedance/upload', files={'file': ('fox.PNG', b'fake-image', 'image/png')},
            )
            assert response.raise_for_status().json()['data']['url'] == 'https://media.example/fba/png/user/asset.png'
            assert captured == {'ext': 'png', 'data': b'fake-image'}

    asyncio.run(run())


def test_storage_service_upload_bytes_delegates_to_oss(monkeypatch):
    calls = []

    class FakeOSS:
        async def upload_bytes(self, **kwargs):
            calls.append(kwargs)
            return 'https://media.example/image.png'

    monkeypatch.setattr('backend.app.cloud.service.resource.providers.storage.oss_client', FakeOSS())
    result = asyncio.run(StorageService('fba').upload_bytes(ext='.PNG', data=b'image'))
    assert result == 'https://media.example/image.png'
    assert calls[0]['data'] == b'image' and calls[0]['key'].startswith('cloud/png/')


@pytest.mark.parametrize('script_name', ['seedance_text_to_video', 'seedance_image_to_video'])
@pytest.mark.parametrize('status', ['succeeded', 'failed', 'cancelled', 'expired'])
def test_scripts_poll_and_print_results(monkeypatch, capsys, script_name, status):
    import importlib
    script = importlib.import_module('backend.scripts.' + script_name)
    create = AsyncMock(return_value=SeedanceCreateTaskResult(id='script-task'))
    snapshots = [
        SeedanceTaskResult(id='script-task', status='queued'),
        SeedanceTaskResult(id='script-task', status=status,
                           content={'video_url': 'https://example.com/video.mp4'} if status == 'succeeded' else None,
                           error={'code': 'TaskFailure', 'message': 'failed'} if status == 'failed' else None),
    ]
    get = AsyncMock(side_effect=snapshots)
    monkeypatch.setattr(script.seedance_service, 'create_task', create)
    monkeypatch.setattr(script.seedance_service, 'get_task', get)
    monkeypatch.setattr(script.asyncio, 'sleep', AsyncMock())
    if status == 'succeeded':
        asyncio.run(script.main())
        assert 'https://example.com/video.mp4' in capsys.readouterr().out
    else:
        with pytest.raises(SystemExit) as caught:
            asyncio.run(script.main())
        assert caught.value.code == 1
    assert create.await_count == 1 and get.await_count == 2
    assert create.await_args.args[0].ratio == '9:16'
