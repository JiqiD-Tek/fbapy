"""NDEF 有效 TLV：入库去掉填充零，JSON 使用十六进制字符串。"""

import re

from typing import Annotated, Any

from pydantic import AfterValidator, BeforeValidator, Field, PlainSerializer, WithJsonSchema, computed_field

from backend.common.schema import SchemaBase
from backend.common.security.ndef import NdefParser


def _decode_ndef_bytes(value: Any) -> bytes:
    if isinstance(value, str):
        if re.fullmatch(r'\s*(?:[0-9a-fA-F]{2}\s*){8,128}', value, flags=re.ASCII) is None:
            raise ValueError('请输入完整的十六进制字节，每字节 2 位，最多 128 字节；支持空格分隔')
        value = bytes.fromhex(value)
    if not isinstance(value, bytes) or not 8 <= len(value) <= 128:
        raise ValueError('ndef_bytes 必须为 8～128 字节的二进制数据或十六进制字符串')
    return NdefParser.normalize(value)


def _encode_ndef_bytes(value: bytes) -> str:
    return value.hex(' ').upper()


NdefBytes = Annotated[
    bytes,
    BeforeValidator(_decode_ndef_bytes),
    Field(min_length=8, max_length=128),
    PlainSerializer(_encode_ndef_bytes, return_type=str, when_used='json'),
    WithJsonSchema({
        'type': 'string',
        'pattern': r'^\s*(?:[0-9a-fA-F]{2}\s*){8,128}$',
        'minLength': 16,
        'description': '每字节 2 位十六进制，最多 128 字节；支持空格分隔，返回大写空格格式，自动去除填充零',
    }),
]


def _validate_card_type(value: bytes) -> bytes:
    if NdefParser.parse(value)['type_name'] != 'jiqid.com:card':
        raise ValueError('卡片的 NDEF 类型必须是 jiqid.com:card')
    return value


def _validate_toy_type(value: bytes) -> bytes:
    if NdefParser.parse(value)['type_name'] != 'jiqid.com:toy':
        raise ValueError('玩偶的 NDEF 类型必须是 jiqid.com:toy')
    return value


CardNdefBytes = Annotated[NdefBytes, AfterValidator(_validate_card_type)]
ToyNdefBytes = Annotated[NdefBytes, AfterValidator(_validate_toy_type)]


class NdefInfo(SchemaBase):
    """从 NDEF 镜像解析的产品信息，只用于返回。"""

    type_name: str = Field(description='External Type 名称，例如 jiqid.com:toy')
    protocol_version: int = Field(description='协议版本，目前为 1')
    product_id: int = Field(description='NDEF 中的两字节产品型号编号，范围 1～65535')


class NdefReadSchemaBase(SchemaBase):
    ndef_bytes: NdefBytes | None = Field(
        None, description='NDEF 有效 TLV（含 FE、不含填充零），返回大写空格分隔十六进制'
    )

    @computed_field(description='NDEF 解析结果；未配置 NDEF 时为 null')
    @property
    def ndef_info(self) -> NdefInfo | None:
        if self.ndef_bytes is None:
            return None
        return NdefInfo.model_validate(NdefParser.parse(self.ndef_bytes))
