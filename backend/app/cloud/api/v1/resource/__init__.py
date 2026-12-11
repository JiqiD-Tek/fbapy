# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : __init__.py
@Author  : OpenAI
@Date    : 2026/03/25
"""

from fastapi import APIRouter

from backend.app.cloud.api.v1.resource.audio import router as audio_router
from backend.app.cloud.api.v1.resource.huoshan import router as huoshan_router
from backend.app.cloud.api.v1.resource.report import router as report_router
from backend.app.cloud.api.v1.resource.script import router as script_router
from backend.app.cloud.api.v1.resource.seedance import router as seedance_router
from backend.app.cloud.api.v1.resource.seedream import router as seedream_router
from backend.app.cloud.api.v1.resource.ximalaya import router as ximalaya_router

router = APIRouter()

router.include_router(ximalaya_router, prefix='/ximalaya', tags=['喜马拉雅'])

router.include_router(huoshan_router, prefix='/huoshan', tags=['火山引擎'])
router.include_router(seedream_router, prefix='/huoshan/seedream', tags=['火山 Seedream 图片生成'])
router.include_router(seedance_router, prefix='/huoshan/seedance', tags=['火山 Seedance 视频生成'])

router.include_router(audio_router, prefix='/audio', tags=['音频'])
router.include_router(script_router, prefix='/scripts', tags=['剧本', '剧本专辑'])

router.include_router(report_router, prefix='/report', tags=['使用报告'])
