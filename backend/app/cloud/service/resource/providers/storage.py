# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : storage.py
@Author  : guhua@jiqid.com
@Date    : 2026/01/13 10:15
"""

import uuid

from backend.common.exception import errors
from backend.common.providers.ali_oss import oss_client
from backend.utils.timezone import timezone


class StorageService:
    CDN_HOST = 'https://media.jiqid.com'

    def __init__(self, product: str = 'fba'):
        self.product = product

    @staticmethod
    def _today() -> str:
        """返回当前日期 + 时分，格式 YYYYMMDDHHMM"""
        return timezone.now().strftime('%Y%m%d%H%M')

    @staticmethod
    def _uuid() -> str:
        """生成唯一 UUID（短）"""
        return uuid.uuid4().hex[:6]

    def create_object_name(self, uid: str, ext: str = 'jpg') -> str:
        filename = f'{self._today()}_{self._uuid()}.{ext}'
        key = f'{self.product}/{ext}/{uid}/{filename}'
        return key

    def get_object_url(self, object_name: str) -> str:
        return f'{self.CDN_HOST}/{object_name}'

    async def upload_bytes(self, *, ext: str, data: bytes) -> str:
        """将文件字节上传到 OSS 并返回 CDN 地址。"""
        normalized_ext = str(ext).strip().lower().lstrip('.')
        if not normalized_ext:
            raise errors.RequestError(msg='文件类型不能为空')
        if not data:
            raise errors.RequestError(msg='上传文件不能为空')

        date_path = timezone.now().strftime('%Y%m%d')
        filename = f'{self._today()}_{self._uuid()}.{ext}'
        object_name = f'cloud/{ext}/{date_path}/{filename}'

        url = await oss_client.upload_bytes(key=object_name, data=data)
        if not url:
            raise errors.GatewayError(msg='文件上传失败')
        return url

    @staticmethod
    def get_sign_url(object_name: str) -> str:
        return oss_client.sign_url(object_name)

    @staticmethod
    def generate_signature():
        return oss_client.generate_signature()


if __name__ == '__main__':
    storage_service = StorageService()
    obj_name = storage_service.create_object_name(uid='D98BB367386B5B18A815EC31F74B43A6')
    print(obj_name)
    print(storage_service.get_object_url(obj_name))
    print(storage_service.get_sign_url(obj_name))
