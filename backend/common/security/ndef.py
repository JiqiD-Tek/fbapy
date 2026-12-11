# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : ndef.py
@Author  : guhua@jiqid.com
@Date    : 2026/12/10 17:02
"""

from collections.abc import Mapping


class NdefParser:
    """解析当前 jiqid 单条 External Type 记录格式。"""

    @staticmethod
    def build(info: Mapping[str, str | int]) -> bytes:
        """根据产品信息生成有效 NDEF TLV，不包含尾部补零。

        输入与 parse() 的输出使用相同的三个字段，可直接互相转换。

        输入示例：
            {
                'type_name': 'jiqid.com:toy',
                'protocol_version': 1,
                'product_id': 2,
            }
        """
        required = ('type_name', 'protocol_version', 'product_id')
        missing = [key for key in required if key not in info]
        if missing:
            raise ValueError(f'NDEF 产品信息缺少字段：{", ".join(missing)}')

        type_name = info['type_name']
        protocol_version = info['protocol_version']
        product_id = info['product_id']
        if not isinstance(type_name, str) or not type_name:
            raise ValueError('type_name 必须是非空字符串')
        if not isinstance(protocol_version, int) or isinstance(protocol_version, bool) or protocol_version != 1:
            raise ValueError('当前只支持 protocol_version=1')
        if not isinstance(product_id, int) or isinstance(product_id, bool) or not 1 <= product_id <= 0xFFFF:
            raise ValueError('product_id 必须是 1～65535 的整数')

        try:
            type_bytes = type_name.encode('ascii')
        except UnicodeEncodeError as exc:
            raise ValueError('type_name 必须只包含 ASCII 字符') from exc
        if not 1 <= len(type_bytes) <= 0xFF:
            raise ValueError('type_name 长度必须在 1～255 字节之间')

        message = (
            bytes([0xD4, len(type_bytes), 3]) + type_bytes + bytes([protocol_version]) + product_id.to_bytes(2, 'big')
        )
        if len(message) > 0xFF:
            raise ValueError('NDEF 消息长度超过单字节 TLV 长度限制')
        ndef_bytes = bytes([0x03, len(message)]) + message + bytes([0xFE])
        # 统一通过解析器校验生成结果，避免生成逻辑与解析逻辑分叉。
        NdefParser.parse(ndef_bytes)
        return ndef_bytes

    @staticmethod
    def normalize(ndef_bytes: bytes | bytearray | memoryview) -> bytes:
        """校验输入，保留有效 TLV 和 FE，去掉 FE 后的填充零。"""
        NdefParser.parse(ndef_bytes)
        raw = bytes(ndef_bytes)
        # 产品 ID 中可能包含 00 或 FE，必须按消息长度截取。
        return raw[: 2 + raw[1] + 1]

    @staticmethod
    def parse(ndef_bytes: bytes | bytearray | memoryview) -> dict[str, str | int]:  # ruff: ignore[complex-structure]
        """输入有效 TLV 或完整 128 字节用户区，返回产品信息。

        返回示例：
            {'type_name': 'jiqid.com:toy',
             'protocol_version': 1, 'product_id': 2}

        数据不符合当前协议时抛出 ValueError。
        """
        if not isinstance(ndef_bytes, (bytes, bytearray, memoryview)):
            # 解析器约定统一以 ValueError 报告无效输入。
            raise ValueError('ndef_bytes 必须是二进制字节数据')  # ruff: ignore[type-check-without-type-error]
        raw = bytes(ndef_bytes)
        if not 8 <= len(raw) <= 128:
            raise ValueError('数据长度不符合 128 字节用户区约定')

        # 前五字节以 toy 为例：03 13 D4 0D 03。
        # raw[0] = 03：NDEF Message TLV。
        # raw[1] = 13：NDEF 消息长 19 字节，不含 TLV 头和 FE。
        # raw[2] = D4：单条、无 ID 的短格式 External Type 记录。
        # raw[3] = 0D：类型名称长 13 字节；card 则为 0E（14）。
        # raw[4] = 03：Payload 长 3 字节，即版本 1 字节 + 产品 ID 2 字节。
        if raw[0] != 0x03 or raw[2] != 0xD4:
            raise ValueError('需要 03 开头、D4 单条短格式的 External Type 记录')
        type_length = raw[3]
        payload_length = raw[4]
        if payload_length != 3:
            raise ValueError('当前 Payload 必须为 3 字节：版本号 + 两字节产品 ID')
        if raw[1] != 3 + type_length + payload_length:
            raise ValueError('NDEF 消息长度与类型、Payload 长度不一致')

        # 根据长度定位 FE，不能搜索第一个 FE，因为产品 ID 中也可能含 FE。
        message_end = 2 + raw[1]
        if message_end >= len(raw) or raw[message_end] != 0xFE:
            raise ValueError('NDEF 数据不完整或缺少结束标记 FE')
        if any(raw[message_end + 1 :]):
            raise ValueError('FE 后只能包含 00 补零')

        # 类型名称实际存储的是 ASCII 字节，例如 6A 69 ... -> jiqid.com:toy。
        payload_start = 5 + type_length
        type_name = raw[5:payload_start].decode('ascii')
        domain, separator, type_suffix = type_name.partition(':')
        if domain != 'jiqid.com' or not separator or not type_suffix:
            raise ValueError('类型名称必须是 jiqid.com:类别')

        protocol_version = raw[payload_start]
        if protocol_version != 1:
            raise ValueError(f'不支持的协议版本：{protocol_version}')
        # 大端序：00 02 -> 2，01 02 -> 258；这是型号编号，不是芯片 UID。
        product_id = int.from_bytes(raw[payload_start + 1 : message_end], byteorder='big')
        if product_id == 0:
            raise ValueError('产品 ID 0000 为保留值')
        return {
            'type_name': type_name,
            'protocol_version': protocol_version,
            'product_id': product_id,
        }
