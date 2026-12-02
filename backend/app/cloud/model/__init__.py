# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : __init__.py.py
@Author  : guhua@jiqid.com
@Date    : 2025/11/25 10:41
"""

from backend.app.cloud.model.app import App as App
from backend.app.cloud.model.baby import Baby as Baby
from backend.app.cloud.model.device import Device as Device
from backend.app.cloud.model.device import DeviceChat as DeviceChat
from backend.app.cloud.model.device_usage import DeviceUsage as DeviceUsage
from backend.app.cloud.model.device_usage import DeviceUsageEvent as DeviceUsageEvent
from backend.app.cloud.model.m2m import device_toy as device_toy
from backend.app.cloud.model.m2m import user_device as user_device

from backend.app.cloud.model.resource.script import Script as Script
from backend.app.cloud.model.resource.script_album import ScriptAlbum as ScriptAlbum
from backend.app.cloud.model.resource.song import Song as Song
from backend.app.cloud.model.resource.song_album import SongAlbum as SongAlbum
from backend.app.cloud.model.toy import Toy as Toy
from backend.app.cloud.model.toy import ToySeries as ToySeries
from backend.app.cloud.model.product import Product as Product
from backend.app.cloud.model.feedback import Feedback as Feedback
from backend.app.cloud.model.firmware import Firmware as Firmware
from backend.app.cloud.model.firmware import FirmwareWhitelist as FirmwareWhitelist
from backend.app.cloud.model.user import User as User
from backend.app.cloud.model.user_quota import UserQuota as UserQuota
from backend.app.cloud.model.user_quota import UserQuotaChange as UserQuotaChange
from backend.app.cloud.model.user_quota import UserQuotaRecharge as UserQuotaRecharge
from backend.app.cloud.model.homepage import Homepage as Homepage
