# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : __init__.py.py
@Author  : guhua@jiqid.com
@Date    : 2025/11/25 11:12
"""

from fastapi import APIRouter

from backend.app.cloud.api.v1.terminal.app import router as app_router
from backend.app.cloud.api.v1.terminal.auth import router as auth_router
from backend.app.cloud.api.v1.terminal.baby import router as baby_router
from backend.app.cloud.api.v1.terminal.card import router as card_router
from backend.app.cloud.api.v1.terminal.device import router as device_router
from backend.app.cloud.api.v1.terminal.toy import router as toy_router
from backend.app.cloud.api.v1.terminal.product import router as product_router
from backend.app.cloud.api.v1.terminal.feedback import router as feedback_router
from backend.app.cloud.api.v1.terminal.firmware import router as firmware_router
from backend.app.cloud.api.v1.terminal.user import router as user_router
from backend.app.cloud.api.v1.terminal.home import router as home_router
from backend.app.cloud.api.v1.terminal.quota import router as quota_router
from backend.app.cloud.api.v1.terminal.recharge import router as recharge_router

router = APIRouter()

router.include_router(app_router, prefix='/app', tags=['app管理'])
router.include_router(auth_router, prefix='/auth', tags=['用户授权'])
router.include_router(baby_router, prefix='/baby', tags=['宝宝管理'])
router.include_router(feedback_router, prefix='/feedback', tags=['反馈管理'])
router.include_router(device_router, prefix='/device', tags=['设备管理'])
router.include_router(toy_router, prefix='/toys', tags=['玩偶'])
router.include_router(card_router, prefix='/cards', tags=['卡片'])
router.include_router(product_router, prefix='/products', tags=['商品'])
router.include_router(firmware_router, prefix='/firmware', tags=['固件管理'])
router.include_router(user_router, prefix='/user', tags=['用户管理'])
router.include_router(home_router, prefix='/home', tags=['首页'])
router.include_router(quota_router, prefix='/quota', tags=['额度'])
router.include_router(recharge_router, prefix='/recharge', tags=['充值'])
