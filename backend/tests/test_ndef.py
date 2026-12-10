# -*- coding: UTF-8 -*-
"""NDEF 用户区解析测试。"""

import pytest

from backend.common.security.ndef import NdefParser

TOY_NDEF = bytes.fromhex(
    '03 13 D4 0D 03 6A 69 71 69 64 2E 63 6F 6D 3A 74 6F 79 01 00 02 FE',
)


def test_parse_complete_128_byte_user_area() -> None:
    """完整用户区包含 FE 后的 00 补齐时，应正确提取产品字段。"""
    result = NdefParser.parse(TOY_NDEF.ljust(128, b'\x00'))

    assert result['type_name'] == 'jiqid.com:toy'
    assert result['category'] == 'toy'
    assert result['protocol_version'] == 1
    assert result['product_id'] == 2


def test_parse_card_type_and_big_endian_product_id() -> None:
    """card 类型名称为 14 字节，产品 ID 01 02 应解析为十进制 258。"""
    card_ndef = bytes.fromhex(
        '03 14 D4 0E 03 6A 69 71 69 64 2E 63 6F 6D 3A 63 61 72 64 01 01 02 FE',
    )

    result = NdefParser.parse(card_ndef)

    assert result['type_name'] == 'jiqid.com:card'
    assert result['category'] == 'card'
    assert result['product_id'] == 0x0102


@pytest.mark.parametrize(
    'data',
    [
        b'',
        TOY_NDEF[:-1],
        TOY_NDEF[:1] + b'\x14' + TOY_NDEF[2:],
        TOY_NDEF[:-4] + b'\x02\x00\x02\xfe',
        TOY_NDEF + b'\x01',
    ],
)
def test_parse_invalid_data(data: bytes) -> None:
    """拒绝截断、长度不符、未知版本和非法尾部。"""
    with pytest.raises(ValueError):
        NdefParser.parse(data)


def test_product_id_can_contain_terminator_byte() -> None:
    """产品 ID 中的 FE 不应被误认为结束标记。"""
    data = TOY_NDEF[:-3] + b'\x01\xfe\xfe'
    assert NdefParser.parse(data)['product_id'] == 510


@pytest.mark.parametrize('padding', [0, 1, 4, 106])
@pytest.mark.parametrize('product_id', [2, 256, 510, 0xFE00, 0xFEFE])
def test_normalize_keeps_payload_and_terminator(padding: int, product_id: int) -> None:
    tlv = TOY_NDEF[:-3] + product_id.to_bytes(2, 'big') + b'\xfe'
    padded = tlv + b'\x00' * padding
    assert NdefParser.normalize(padded) == tlv
    assert NdefParser.normalize(bytearray(padded)) == tlv
    assert NdefParser.normalize(memoryview(padded)) == tlv
    assert NdefParser.normalize(NdefParser.normalize(padded)) == tlv
    assert NdefParser.parse(tlv)['product_id'] == product_id


@pytest.mark.parametrize(
    'data',
    [
        TOY_NDEF[:-1],
        TOY_NDEF + b'\x00\x01',
        TOY_NDEF.ljust(129, b'\x00'),
        b'',
    ],
)
def test_normalize_rejects_invalid_content(data: bytes) -> None:
    with pytest.raises(ValueError):
        NdefParser.normalize(data)
