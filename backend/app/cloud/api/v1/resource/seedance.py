"""火山 Seedance 视频生成任务接口。"""

from typing import Annotated

from fastapi import APIRouter, Path

from backend.app.cloud.service.resource.huoshan.seedance.schemas import (
    SeedanceCreateTaskParam,
    SeedanceCreateTaskResult,
    SeedanceTaskResult,
)
from backend.app.cloud.service.resource.huoshan.seedance.service import seedance_service
from backend.common.response.response_schema import ResponseSchemaModel, response_base
from backend.common.security.jwt import DependsJwtAuth

router = APIRouter(dependencies=[])


@router.post('/tasks', summary='创建 Seedance 视频生成任务')
async def create_task(obj: SeedanceCreateTaskParam) -> ResponseSchemaModel[SeedanceCreateTaskResult]:
    return response_base.success(data=await seedance_service.create_task(obj))


@router.get('/tasks/{task_id}', summary='查询 Seedance 视频生成任务')
async def get_task(
        task_id: Annotated[str, Path(min_length=1, description='Seedance 任务 ID')],
) -> ResponseSchemaModel[SeedanceTaskResult]:
    return response_base.success(data=await seedance_service.get_task(task_id))
