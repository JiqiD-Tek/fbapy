"""NDEF 有效 TLV：入库去掉填充零，JSON 使用十六进制字符串。"""

import re

from typing import Annotated, Any

from pydantic import AfterValidator, BeforeValidator, Field, PlainSerializer, WithJsonSchema, computed_field

from backend.common.schema import SchemaBase
from backend.common.security.ndef import NdefParser


def _decode_ndef_bytes(value: Any) -> bytes:
    if isinstance(value, str):
        if re.fullmatch(r'(?:[0-9a-fA-F]{2}){8,128}', value) is None:
            raise ValueError('ndef_bytes 必须为 8～128 字节的十六进制字符串，支持有效 TLV 或补零后的用户区')
        value = bytes.fromhex(value)
    if not isinstance(value, bytes) or not 8 <= len(value) <= 128:
        raise ValueError('ndef_bytes 必须为 8～128 字节的二进制数据或十六进制字符串')
    return NdefParser.normalize(value)


def _encode_ndef_bytes(value: bytes) -> str:
    return value.hex()


NdefBytes = Annotated[
    bytes,
    BeforeValidator(_decode_ndef_bytes),
    Field(min_length=8, max_length=128),
    PlainSerializer(_encode_ndef_bytes, return_type=str, when_used='json'),
    WithJsonSchema({
        'type': 'string',
        'pattern': '^(?:[0-9a-fA-F]{2}){8,128}$',
        'minLength': 16,
        'maxLength': 256,
        'description': 'NDEF 有效 TLV 十六进制字符串（含 FE）；接受至多 128 字节用户区，自动去除填充零',
    }),
]


def _validate_card_category(value: bytes) -> bytes:
    if NdefParser.parse(value)['category'] != 'card':
        raise ValueError('卡片的 NDEF 类型必须是 jiqid.com:card')
    return value


def _validate_toy_category(value: bytes) -> bytes:
    if NdefParser.parse(value)['category'] != 'toy':
        raise ValueError('玩偶的 NDEF 类型必须是 jiqid.com:toy')
    return value


CardNdefBytes = Annotated[NdefBytes, AfterValidator(_validate_card_category)]
ToyNdefBytes = Annotated[NdefBytes, AfterValidator(_validate_toy_category)]


class NdefInfo(SchemaBase):
    """从 NDEF 镜像解析的产品信息，只用于返回。"""

    type_name: str = Field(description='External Type 名称，例如 jiqid.com:toy')
    category: str = Field(description='产品类别，例如 toy、card')
    protocol_version: int = Field(description='协议版本，目前为 1')
    product_id: int = Field(description='NDEF 中的两字节产品型号编号，范围 1～65535')


class NdefReadSchemaBase(SchemaBase):
    ndef_bytes: NdefBytes | None = Field(None, description='NDEF 有效 TLV（含 FE、不含填充零），以十六进制传输')

    @computed_field(description='NDEF 解析结果；未配置 NDEF 时为 null')
    @property
    def ndef_info(self) -> NdefInfo | None:
        if self.ndef_bytes is None:
            return None
        return NdefInfo.model_validate(NdefParser.parse(self.ndef_bytes))
