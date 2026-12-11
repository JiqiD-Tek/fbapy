"""Seedream 参数、真实 HTTP 请求结构、失败路径和 API 路由验证。"""

import asyncio
import base64
import json

from typing import Any

import httpx
import pytest

from fastapi import FastAPI
from pydantic import ValidationError

from backend.app.cloud.api.v1.resource import seedream as api
from backend.app.cloud.service.resource.huoshan.seedream import schemas
from backend.app.cloud.service.resource.huoshan.seedream.schemas import (
    SeedreamImageToImageParam,
    SeedreamTextToImageParam,
)
from backend.app.cloud.service.resource.huoshan.seedream.service import SeedreamService
from backend.common.exception import errors
from backend.common.security.jwt import DependsJwtAuth
from backend.core.conf import settings

SEEDREAM_REFERENCE_IMAGE_URL = 'https://media.jiqid.com/cloud/jpg/20261211/202612111600_2b47a2.jpg'


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, 'DOUBAO_API_KEY', ' test-key ')
    monkeypatch.setattr(settings, 'DOUBAO_BASE_URL', 'https://ark.example/api/v3/')


@pytest.mark.usefixtures('configured')
@pytest.mark.parametrize(
    'image',
    [
        None,
        'https://example.com/ref.png',
        ['https://example.com/a.png'] * 10,
        'data:image/png;base64,' + base64.b64encode(b'image').decode(),
    ],
)
def test_request_payload_and_both_response_formats(image: str | list[str] | None) -> None:
    captured = []

    def handle(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={'x-request-id': 'request-1'},
            json={
                'model': 'doubao-seedream-5-5-261028',
                'created': 123,
                'data': [{'url': 'https://result.example/image.png', 'size': '2048x2048'}],
                'usage': {'generated_images': 1},
            },
        )

    service = SeedreamService(transport=httpx.MockTransport(handle))
    if image is None:
        result = asyncio.run(service.text_to_image(SeedreamTextToImageParam(prompt=' fox ', background='transparent')))
    else:
        result = asyncio.run(
            service.image_to_image(
                SeedreamImageToImageParam(
                    prompt=' fox ',
                    image=image,
                    background='transparent',
                )
            )
        )
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == 'https://ark.example/api/v3/images/generations'
    assert request.headers['Authorization'] == 'Bearer test-key'
    payload = json.loads(request.content)
    assert payload == {
        'model': settings.SEEDREAM_MODEL,
        'prompt': 'fox',
        'size': '2K',
        'output_format': 'png',
        'background': 'transparent',
        'response_format': 'url',
        'watermark': True,
    } | ({} if image is None else {'image': image})
    assert result.data[0].url == 'https://result.example/image.png'
    assert result.request_id == 'request-1' and result.usage == {'generated_images': 1}


@pytest.mark.usefixtures('configured')
def test_custom_model_base64_output_and_partial_errors() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)['model'] == 'ep-custom'
        assert json.loads(request.content)['response_format'] == 'b64_json'
        return httpx.Response(
            200,
            json={
                'data': [
                    {'b64_json': 'aW1hZ2U='},
                    {'error': {'code': 'ContentFilter', 'message': 'filtered'}},
                ]
            },
        )

    service = SeedreamService(transport=httpx.MockTransport(handle))
    result = asyncio.run(
        service.text_to_image(
            SeedreamTextToImageParam(
                prompt='fox',
                model='ep-custom',
                response_format='b64_json',
                size='1536x1024',
                watermark=False,
            )
        )
    )
    assert result.model == 'ep-custom' and result.data[0].b64_json == 'aW1hZ2U='
    assert result.data[1].error.code == 'ContentFilter'


@pytest.mark.parametrize(
    'values',
    [
        {'prompt': '  '},
        {'prompt': 'fox', 'model': ' '},
        {'prompt': 'fox', 'size': 'auto'},
        {'prompt': 'fox', 'size': '4K'},
        {'prompt': 'fox', 'size': '64x64'},
        {'prompt': 'fox', 'size': '4096x4096'},
        {'prompt': 'fox', 'size': '32768x32'},
        {'prompt': 'fox', 'background': 'transparent', 'output_format': 'jpeg'},
        {'prompt': 'fox', 'image': 'https://example.com/ref.png'},
    ],
)
def test_invalid_text_parameters(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SeedreamTextToImageParam.model_validate(values)


@pytest.mark.parametrize(
    'image',
    [
        None,
        '',
        [],
        ['https://example.com/a.png'] * 11,
        'file:///tmp/a.png',
        'not-an-image',
        'data:image/png;base64,',
        'data:image/png;base64,!!!',
        'data:image/PNG;base64,aA==',
    ],
)
def test_invalid_reference_images(image: Any) -> None:
    with pytest.raises(ValidationError):
        SeedreamImageToImageParam(prompt='edit', image=image)


def test_base64_image_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schemas, 'MAX_IMAGE_BYTES', 3)
    valid = 'data:image/png;base64,' + base64.b64encode(b'abc').decode()
    SeedreamImageToImageParam(prompt='edit', image=valid)
    with pytest.raises(ValidationError):
        SeedreamImageToImageParam(prompt='edit', image='data:image/png;base64,' + base64.b64encode(b'abcd').decode())


@pytest.mark.usefixtures('configured')
@pytest.mark.parametrize(
    ('status', 'error_type'),
    [
        (400, errors.RequestError),
        (401, errors.ServerError),
        (403, errors.ServerError),
        (429, errors.RequestError),
        (500, errors.GatewayError),
        (200, errors.GatewayError),
    ],
)
def test_upstream_errors_are_mapped_without_retry(status: int, error_type: type[Exception]) -> None:
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            status,
            json={'error': {'code': 'ProviderError', 'message': 'private provider detail'}},
            headers={'x-tt-logid': 'failure-id'},
        )

    with pytest.raises(error_type) as caught:
        asyncio.run(
            SeedreamService(transport=httpx.MockTransport(handle)).text_to_image(
                SeedreamTextToImageParam(prompt='fox'),
            )
        )
    assert len(requests) == 1
    assert caught.value.data['upstream_code'] == 'ProviderError'
    assert caught.value.data['request_id'] == 'failure-id'
    assert 'private provider detail' not in str(caught.value)


@pytest.mark.usefixtures('configured')
def test_raw_http_status_error_is_mapped() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={'error': {'code': 'InvalidParameter', 'message': 'bad image'}})

    with pytest.raises(errors.RequestError) as caught:
        asyncio.run(
            SeedreamService(transport=httpx.MockTransport(handle)).image_to_image(
                SeedreamImageToImageParam(prompt='edit', image='https://example.com/ref.png'),
            )
        )
    assert caught.value.data['upstream_code'] == 'InvalidParameter'


@pytest.mark.usefixtures('configured')
@pytest.mark.parametrize(
    'body',
    [
        [],
        {},
        {'data': []},
        {'data': [{}]},
        {
            'data': [
                {'error': {'code': 'Filtered', 'message': 'filtered'}},
            ]
        },
    ],
)
def test_invalid_or_empty_upstream_result(body: Any) -> None:
    service = SeedreamService(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)))
    with pytest.raises(errors.GatewayError):
        asyncio.run(service.text_to_image(SeedreamTextToImageParam(prompt='fox')))


@pytest.mark.usefixtures('configured')
@pytest.mark.parametrize('kind', ['network', 'timeout', 'non-json', 'total-timeout'])
def test_transport_failures(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def handle(request: httpx.Request) -> httpx.Response:
        if kind == 'network':
            raise httpx.ConnectError('offline', request=request)
        if kind == 'timeout':
            raise httpx.ReadTimeout('timeout', request=request)
        if kind == 'total-timeout':
            await asyncio.Event().wait()
        return httpx.Response(200, content=b'not-json')

    if kind == 'total-timeout':
        monkeypatch.setattr(SeedreamService, 'TIMEOUT_SECONDS', 0.01)
    with pytest.raises(errors.GatewayError):
        asyncio.run(
            SeedreamService(transport=httpx.MockTransport(handle)).text_to_image(
                SeedreamTextToImageParam(prompt='fox'),
            )
        )


def test_missing_credentials_fail_before_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, 'DOUBAO_API_KEY', '')

    def handle(_request: httpx.Request) -> httpx.Response:
        pytest.fail('Missing credentials must not issue a request')

    with pytest.raises(errors.ServerError):
        asyncio.run(
            SeedreamService(transport=httpx.MockTransport(handle)).text_to_image(
                SeedreamTextToImageParam(prompt='fox'),
            )
        )


@pytest.mark.usefixtures('configured')
def test_api_routes_payloads_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={'data': [{'url': 'https://result.example/image.png'}]})

    monkeypatch.setattr(api, 'seedream_service', SeedreamService(transport=httpx.MockTransport(handle)))
    app = FastAPI()
    app.include_router(api.router, prefix='/seedream')
    app.dependency_overrides[DependsJwtAuth.dependency] = lambda: 'test-user'

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            text = await client.post('/seedream/text-to-image', json={'prompt': 'a fox'})
            assert text.raise_for_status().json()['data']['data'][0]['url'] == 'https://result.example/image.png'
            image = await client.post(
                '/seedream/image-to-image',
                json={
                    'prompt': 'edit',
                    'image': ['https://example.com/ref.png'],
                    'background': 'opaque',
                },
            )
            assert image.status_code == 200
            assert (await client.post('/seedream/image-to-image', json={'prompt': 'edit'})).status_code == 422
            assert (
                await client.post(
                    '/seedream/text-to-image',
                    json={
                        'prompt': 'a fox',
                        'output_format': 'jpeg',
                        'background': 'transparent',
                    },
                )
            ).status_code == 422
        assert len(requests) == 2 and 'image' not in requests[0] and len(requests[1]['image']) == 1

    asyncio.run(run())
    from backend.app.cloud.api.router import v1

    full_app = FastAPI()
    full_app.include_router(v1)
    paths = full_app.openapi()['paths']
    prefix = f'{settings.FASTAPI_API_V1_PATH}/resource/huoshan/seedream'
    assert 'post' in paths[f'{prefix}/text-to-image'] and 'post' in paths[f'{prefix}/image-to-image']
    assert all(
        DependsJwtAuth.dependency in [d.call for d in route.dependant.dependencies] for route in api.router.routes
    )


@pytest.mark.usefixtures('configured')
def test_provided_reference_image_is_sent_to_seedream() -> None:
    captured: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={'data': [{'url': 'https://result.example/manhua.png'}]})

    service = SeedreamService(transport=httpx.MockTransport(handle))
    result = asyncio.run(
        service.image_to_image(
            SeedreamImageToImageParam(
                prompt='将人物转换成精致的漫画风格，保留人物姿态和面部特征',
                image=SEEDREAM_REFERENCE_IMAGE_URL,
                size='1728x2304',
                output_format='png',
                background='auto',
                response_format='url',
            )
        )
    )
    assert captured[0]['image'] == SEEDREAM_REFERENCE_IMAGE_URL
    assert captured[0]['size'] == '1728x2304'
    assert result.data[0].url == 'https://result.example/manhua.png'
