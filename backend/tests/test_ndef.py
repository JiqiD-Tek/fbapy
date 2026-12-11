# -*- coding: UTF-8 -*-
"""NDEF 用户区解析测试。"""

import pytest

from pydantic import TypeAdapter, ValidationError

from backend.app.cloud.schema.ndef import NdefBytes
from backend.common.security.ndef import NdefParser

TOY_NDEF = bytes.fromhex(
    '03 13 D4 0D 03 6A 69 71 69 64 2E 63 6F 6D 3A 74 6F 79 01 00 02 FE',
)


def test_parse_complete_128_byte_user_area() -> None:
    """完整用户区包含 FE 后的 00 补齐时，应正确提取产品字段。"""
    result = NdefParser.parse(TOY_NDEF.ljust(128, b'\x00'))

    assert result['type_name'] == 'jiqid.com:toy'
    assert set(result) == {'type_name', 'protocol_version', 'product_id'}
    assert result['protocol_version'] == 1
    assert result['product_id'] == 2


def test_parse_card_type_and_big_endian_product_id() -> None:
    """card 类型名称为 14 字节，产品 ID 01 02 应解析为十进制 258。"""
    card_ndef = bytes.fromhex(
        '03 14 D4 0E 03 6A 69 71 69 64 2E 63 6F 6D 3A 63 61 72 64 01 01 02 FE',
    )

    result = NdefParser.parse(card_ndef)

    assert result['type_name'] == 'jiqid.com:card'
    assert set(result) == {'type_name', 'protocol_version', 'product_id'}
    assert result['product_id'] == 0x0102


def test_build_from_parsed_info() -> None:
    info = {
        'type_name': 'jiqid.com:toy',
        'protocol_version': 1,
        'product_id': 2,
    }

    assert NdefParser.build(info) == TOY_NDEF
    assert NdefParser.parse(NdefParser.build(info)) == info


def test_build_accepts_parsed_info() -> None:
    info = NdefParser.parse(TOY_NDEF)
    assert NdefParser.build(info) == TOY_NDEF


@pytest.mark.parametrize('product_id', [1, 2, 0x0102, 0xFE00, 0xFEFE, 0xFFFF])
def test_build_preserves_two_byte_product_id(product_id: int) -> None:
    info = {
        'type_name': 'jiqid.com:card',
        'protocol_version': 1,
        'product_id': product_id,
    }

    generated = NdefParser.build(info)
    assert NdefParser.parse(generated) == info
    assert generated.endswith(b'\xfe')


def test_build_hex_display_has_two_uppercase_digits_per_byte() -> None:
    generated = NdefParser.build(NdefParser.parse(TOY_NDEF))
    displayed = generated.hex(' ').upper()
    assert displayed == '03 13 D4 0D 03 6A 69 71 69 64 2E 63 6F 6D 3A 74 6F 79 01 00 02 FE'
    assert bytes.fromhex(displayed) == generated


@pytest.mark.parametrize('value', [TOY_NDEF.hex(), TOY_NDEF.hex(' ').upper(), TOY_NDEF.hex('\n')])
def test_hex_input_and_display_round_trip(value: str) -> None:
    adapter = TypeAdapter(NdefBytes)
    parsed = adapter.validate_python(value)
    assert parsed == TOY_NDEF
    displayed = adapter.dump_python(parsed, mode='json')
    assert displayed == '03 13 D4 0D 03 6A 69 71 69 64 2E 63 6F 6D 3A 74 6F 79 01 00 02 FE'
    assert adapter.validate_python(displayed) == parsed


@pytest.mark.parametrize(
    'value',
    [
        '0 3' + TOY_NDEF.hex()[2:],
        TOY_NDEF.hex()[:-1],
        '0x' + TOY_NDEF.hex(),
        'gg' + TOY_NDEF.hex()[2:],
        (TOY_NDEF.ljust(129, b'\x00')).hex(' '),
    ],
)
def test_hex_input_rejects_incomplete_bytes(value: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(NdefBytes).validate_python(value)


@pytest.mark.parametrize('category_length', [109, 110])
def test_build_user_area_size_limit(category_length: int) -> None:
    category = 'x' * category_length
    info = {'type_name': f'jiqid.com:{category}', 'protocol_version': 1, 'product_id': 2}
    if category_length == 109:
        assert len(NdefParser.build(info)) == 128
    else:
        with pytest.raises(ValueError):
            NdefParser.build(info)


@pytest.mark.parametrize(
    'info',
    [
        {},
        {'type_name': 'example.com:toy', 'protocol_version': 1, 'product_id': 2},
        {'type_name': 'jiqid.com:', 'protocol_version': 1, 'product_id': 2},
        {'type_name': 'jiqid.com', 'protocol_version': 1, 'product_id': 2},
        {'type_name': 'jiqid.com:toy', 'protocol_version': 2, 'product_id': 2},
        {'type_name': 'jiqid.com:toy', 'protocol_version': 1, 'product_id': 0},
        {'type_name': 'jiqid.com:toy', 'protocol_version': 1, 'product_id': 0x10000},
        {'type_name': 'jiqid.com:玩偶', 'protocol_version': 1, 'product_id': 2},
    ],
)
def test_build_rejects_invalid_info(info: dict[str, str | int]) -> None:
    with pytest.raises(ValueError):
        NdefParser.build(info)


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
