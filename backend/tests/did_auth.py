# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : did_auth.py
@Author  : guhua@jiqid.com
@Date    : 2026/12/01 16:28
"""
from backend.common.log import log

from backend.common.security.auth import identity_verifier, RequestBuilder


# ------------------ 测试 ------------------
def main(mac: str) -> None:
    credentials = identity_verifier.derive_credentials(mac)
    log.debug(f'三元组: {credentials}')

    reg_data = RequestBuilder.build_registration_request(credentials['mac'], credentials['did'], credentials['key'])
    log.debug(f'注册数据: {reg_data}')

    valid = identity_verifier.verify(**reg_data)
    log.debug(f'验证结果: {valid}')


if __name__ == '__main__':
    MAC = 'C4:1C:9C:09:C9:81'
    MAC = '3E:96:10:BA:61:2F'
    MAC = '8c:bf:ea:1c:dc:44'
    MAC = '7C:DF:A1:E0:B1:C8'
    MAC = '5C:8A:A9:A5:EA:6B'
    MAC = 'AC:27:6E:AC:A1:28'
    MAC = 'ac:27:6e:ac:a1:a0'
    MAC = 'ac:27:6e:ac:a1:90'
    MAC = 'ac:27:6e:ac:a2:3c'
    MAC = 'ac:27:6e:ac:a2:3d'
    MAC = 'ac:27:6e:ac:a2:3e'
    MAC = '8C:BF:EA:1C:DC:44'
    log.debug(f'MAC: {MAC}')
    main(mac=MAC)
