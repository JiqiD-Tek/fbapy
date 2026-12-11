"""火山 Seedance 视频生成任务接口。"""

from pathlib import PurePath
from typing import Annotated

from fastapi import APIRouter, File, Path, UploadFile

from backend.app.cloud.service.resource.huoshan.seedance.schemas import (
    SeedanceCreateTaskParam,
    SeedanceCreateTaskResult,
    SeedanceTaskResult,
)
from backend.app.cloud.service.resource.huoshan.seedance.service import seedance_service
from backend.app.cloud.service.resource.providers.storage import StorageService
from backend.common.exception import errors
from backend.common.response.response_schema import ResponseSchemaModel, response_base
from backend.core.conf import settings

router = APIRouter(dependencies=[])


@router.post('/upload', summary='上传 Seedance 图片参考素材')
async def upload_image(
        file: Annotated[UploadFile, File(description='图片文件')],
) -> ResponseSchemaModel[dict[str, str]]:
    """上传图片到 OSS，返回可直接作为 Seedance image_url 的 CDN 地址。"""
    filename = str(file.filename or '').strip()
    extension = PurePath(filename).suffix.lower().lstrip('.')
    if extension not in settings.UPLOAD_IMAGE_EXT_INCLUDE:
        raise errors.RequestError(msg=f'图片格式不支持，仅支持：{", ".join(settings.UPLOAD_IMAGE_EXT_INCLUDE)}')
    if file.content_type and not file.content_type.lower().startswith('image/'):
        raise errors.RequestError(msg='上传文件必须是图片')

    data = await file.read(settings.UPLOAD_IMAGE_SIZE_MAX + 1)
    await file.close()
    if len(data) > settings.UPLOAD_IMAGE_SIZE_MAX:
        raise errors.RequestError(msg='图片超出最大限制，请重新选择')

    url = await StorageService().upload_bytes(ext=extension, data=data)
    return response_base.success(data={'url': url})


@router.post('/tasks', summary='创建 Seedance 视频生成任务')
async def create_task(obj: SeedanceCreateTaskParam) -> ResponseSchemaModel[SeedanceCreateTaskResult]:
    return response_base.success(data=await seedance_service.create_task(obj))


@router.get('/tasks/{task_id}', summary='查询 Seedance 视频生成任务')
async def get_task(
        task_id: Annotated[str, Path(min_length=1, description='Seedance 任务 ID')],
) -> ResponseSchemaModel[SeedanceTaskResult]:
    return response_base.success(data=await seedance_service.get_task(task_id))
