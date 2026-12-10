# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : ndef.py
@Author  : guhua@jiqid.com
@Date    : 2026/12/10 17:02
"""


class NdefParser:
    """解析当前 jiqid 单条 External Type 记录格式。"""

    @staticmethod
    def normalize(ndef_bytes: bytes | bytearray | memoryview) -> bytes:
        """校验输入，保留有效 TLV 和 FE，去掉 FE 后的填充零。"""
        NdefParser.parse(ndef_bytes)
        raw = bytes(ndef_bytes)
        # 产品 ID 中可能包含 00 或 FE，必须按消息长度截取。
        return raw[:2 + raw[1] + 1]

    @staticmethod
    def parse(ndef_bytes: bytes | bytearray | memoryview) -> dict[str, str | int]:  # ruff: ignore[complex-structure]
        """输入有效 TLV 或完整 128 字节用户区，返回产品信息。

        返回示例：
            {'type_name': 'jiqid.com:toy', 'category': 'toy',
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
        if any(raw[message_end + 1:]):
            raise ValueError('FE 后只能包含 00 补零')

        # 类型名称实际存储的是 ASCII 字节，例如 6A 69 ... -> jiqid.com:toy。
        payload_start = 5 + type_length
        type_name = raw[5:payload_start].decode('ascii')
        domain, separator, category = type_name.partition(':')
        if domain != 'jiqid.com' or not separator or not category:
            raise ValueError('类型名称必须是 jiqid.com:类别')

        protocol_version = raw[payload_start]
        if protocol_version != 1:
            raise ValueError(f'不支持的协议版本：{protocol_version}')
        # 大端序：00 02 -> 2，01 02 -> 258；这是型号编号，不是芯片 UID。
        product_id = int.from_bytes(raw[payload_start + 1:message_end], byteorder='big')
        if product_id == 0:
            raise ValueError('产品 ID 0000 为保留值')
        return {
            'type_name': type_name,
            'category': category,
            'protocol_version': protocol_version,
            'product_id': product_id,
        }
