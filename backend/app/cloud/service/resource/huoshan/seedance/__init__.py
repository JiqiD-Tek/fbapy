"""Seedance 视频生成服务。"""

from backend.app.cloud.service.resource.huoshan.seedance.schemas import (
    SeedanceContentItem as SeedanceContentItem,
    SeedanceCreateTaskParam as SeedanceCreateTaskParam,
    SeedanceCreateTaskResult as SeedanceCreateTaskResult,
    SeedanceTaskResult as SeedanceTaskResult,
)
from backend.app.cloud.service.resource.huoshan.seedance.service import (
    SeedanceService as SeedanceService,
    seedance_service as seedance_service,
)
