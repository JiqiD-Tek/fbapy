"""火山 Seedream 文生图与图生图接口。"""

from fastapi import APIRouter

from backend.app.cloud.service.resource.huoshan.seedream.schemas import (
    SeedreamImageToImageParam,
    SeedreamResult,
    SeedreamTextToImageParam,
)
from backend.app.cloud.service.resource.huoshan.seedream.service import seedream_service
from backend.common.response.response_schema import ResponseSchemaModel, response_base
from backend.common.security.jwt import DependsJwtAuth

router = APIRouter(dependencies=[DependsJwtAuth])


@router.post('/text-to-image', summary='Seedream 文生图')
async def text_to_image(obj: SeedreamTextToImageParam) -> ResponseSchemaModel[SeedreamResult]:
    return response_base.success(data=await seedream_service.text_to_image(obj))


@router.post('/image-to-image', summary='Seedream 图生图（单图或多参考图）')
async def image_to_image(obj: SeedreamImageToImageParam) -> ResponseSchemaModel[SeedreamResult]:
    return response_base.success(data=await seedream_service.image_to_image(obj))
