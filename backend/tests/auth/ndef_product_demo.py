# -*- coding: utf-8 -*-
"""jiqid 产品 NDEF 编码教学示例：解释 03 13 D4 0D 03 的每个字节。

直接运行（只使用 Python 标准库）：
    python backend/tests/auth/ndef_product_demo.py

本示例约定：
    类型名称：jiqid.com:toy / jiqid.com:card / jiqid.com:ball。
    Payload：协议版本 1 字节 + 产品 ID 2 字节（大端序）。
    用户区：32 个块，每块 4 字节，共 128 字节；块号为用户区相对编号。

标准规定 TLV/NDEF 的封装；域名、产品类别、版本和产品 ID 是我们的业务约定。
类型名称本身也会编码为二进制字节，不是仅供注释阅读的文字。

孙悟空玩偶（版本 1，产品 ID = 2）的完整 TLV：
    03 13                         TLV 头：NDEF 消息，长度 0x13 = 19 字节
    D4 0D 03                      NDEF 头：记录标志、类型名称长度、Payload 长度
    6A 69 71 69 64 2E 63 6F 6D    ASCII "jiqid.com"
    3A 74 6F 79                   ASCII ":toy"
    01 00 02                      版本 1，产品 ID = 0x0002
    FE                            TLV 结束标记

重要的两个层次：
    03 13 | [D4 0D 03 + 类型名称 + Payload] | FE
             <--------- 19 字节 --------->
    长度 0x13 不包括外层 03 13，也不包括 FE，更不包括后面的补零。

本文件只生成内存中的字节并打印说明，不连接读写器。
现有 fm13hs01_demo.py 提到了 ISO15693；不能仅凭每块 4 字节就认定为 Type 2。
实际标签的 CC、保留区域和 TLV 起始位置须按芯片及其 NDEF Mapping 确定。
"""

DOMAIN = 'jiqid.com'
PRODUCT_CATEGORIES = ('toy', 'card', 'ball')
PROTOCOL_VERSION = 0x01
USER_BLOCK_COUNT = 32
BYTES_PER_BLOCK = 4
USER_AREA_SIZE = USER_BLOCK_COUNT * BYTES_PER_BLOCK

# TLV（Tag-Length-Value）：类型、长度、内容。
NDEF_TLV_TAG = 0x03
TERMINATOR_TLV_TAG = 0xFE

# NDEF 记录头占 1 字节，按 bit7 到 bit0 排列：
#   MB ME CF SR IL TNF(3 bit)
#    1  1  0  1  0  100     = 11010100（二进制）= D4（十六进制）
# MB = 1：消息中的第一条记录。
# ME = 1：消息中的最后一条记录；MB/ME 都为 1，表示消息只有这一条记录。
# CF = 0：未分块。
# SR = 1：短记录，Payload 长度字段占 1 字节。
# IL = 0：不包含记录 ID，也就没有 ID_LENGTH 字段。
# TNF = 4：NFC Forum External Type，类型名称采用“域名:类型”的形式。
MESSAGE_BEGIN = 0x80
MESSAGE_END = 0x40
SHORT_RECORD = 0x10
TNF_EXTERNAL_TYPE = 0x04
RECORD_HEADER = MESSAGE_BEGIN | MESSAGE_END | SHORT_RECORD | TNF_EXTERNAL_TYPE


def build_ndef_message(category: str, product_id: int) -> bytes:
    """生成一条短格式 External Type 记录组成的 NDEF 消息，不包含外层 TLV。"""
    if category not in PRODUCT_CATEGORIES:
        raise ValueError(f'类别必须是 {PRODUCT_CATEGORIES} 之一')
    if not 1 <= product_id <= 0xFFFF:
        raise ValueError('产品 ID 必须在 1～65535 之间，0000 保留')

    # 域名用于标识协议归属；读取时不需要联网，也不需要发送 DNS 请求。
    # ASCII 字符会真实存入用户区，例如 j -> 0x6A，: -> 0x3A。
    # 类型名称不带 https://，也不带 urn:nfc:ext: 前缀。
    type_name = f'{DOMAIN}:{category}'.encode('ascii')

    # 大端序：高字节在前，低字节在后。例如 2 -> 00 02，258 -> 01 02。
    # 类别已经包含在 type_name 中，所以 Payload 不再重复保存类别编号。
    payload = bytes([PROTOCOL_VERSION]) + product_id.to_bytes(2, byteorder='big')

    # 对于 toy：len(type_name)=13=0x0D，len(payload)=3=0x03。
    # bytes([0xD4, 0x0D, 0x03]) 创建的是 3 个字节，不是字符串 "D4 0D 03"。
    record_prefix = bytes([RECORD_HEADER, len(type_name), len(payload)])
    return record_prefix + type_name + payload


def build_user_area(category: str, product_id: int) -> bytes:
    """给 NDEF 消息加上 TLV 外层、结束标记，并补零到 128 字节。"""
    message = build_ndef_message(category, product_id)

    # 本示例消息较短，使用单字节 TLV 长度。
    # 长度达到 255 时，TLV 必须采用 FF + 两字节长度的扩展形式；本示例不使用。
    if len(message) >= 0xFF:
        raise ValueError('本示例只支持 NDEF 消息长度小于 255 字节的短 TLV')

    # 对于 toy：3 字节记录头 + 13 字节类型名称 + 3 字节 Payload = 19 = 0x13。
    # 注意：这里的第一个 03 是 TLV 类型，记录头里的 03 是 Payload 长度。
    tlv = bytes([NDEF_TLV_TAG, len(message)]) + message + bytes([TERMINATOR_TLV_TAG])
    if len(tlv) > USER_AREA_SIZE:
        raise ValueError('生成的数据超出 128 字节用户区')

    # FE 已表示有效 TLV 数据结束。后面补 00，形成完整的用户区写入镜像。
    return tlv.ljust(USER_AREA_SIZE, b'\x00')


def explain_user_area(user_area: bytes) -> None:
    """逐字节解释本文件生成的单记录格式；这不是通用 NDEF 解析器。"""
    message_length = user_area[1]
    type_length = user_area[3]
    payload_length = user_area[4]
    type_start = 5  # TLV 头 2 字节 + 本例 NDEF 头 3 字节。
    payload_start = type_start + type_length
    terminator_offset = 2 + message_length
    type_name = user_area[type_start:payload_start].decode('ascii')

    print(f'类型名称：{type_name}')
    print(f'完整 TLV（{terminator_offset + 1} 字节）：')
    print(user_area[:terminator_offset + 1].hex(' ').upper())
    print()
    print('前 5 个字节的作用：')
    print(f'  [0] {user_area[0]:02X}：TLV 类型，表示后面是 NDEF 消息')
    print(f'  [1] {message_length:02X}：NDEF 消息长度，十进制 {message_length} 字节')
    print(f'  [2] {user_area[2]:02X}：单条、未分块、无 ID 的短格式 External Type 记录')
    print(f'  [3] {type_length:02X}：类型名称长度，十进制 {type_length} 字节')
    print(f'  [4] {payload_length:02X}：Payload 长度，十进制 {payload_length} 字节')
    print(f'  消息长度 = 3 + {type_length} + {payload_length} = {message_length}')
    print('  两个 03 的数值虽然相同，但所在字段不同，含义也不同。')
    print()

    descriptions = [
        'TLV 类型：NDEF Message',
        f'TLV 长度：{message_length} 字节',
        '记录标志：MB=1 ME=1 CF=0 SR=1 IL=0 TNF=100',
        f'类型名称长度：{type_length} 字节',
        f'Payload 长度：{payload_length} 字节',
    ]
    descriptions.extend(f'类型名称 ASCII 字符：{character!r}' for character in type_name)
    descriptions.extend([
        f'业务协议版本：{user_area[payload_start]}',
        '产品 ID 高字节（大端序）',
        '产品 ID 低字节（大端序）',
        'TLV 结束标记',
    ])

    print('逐字节说明（偏移为用户区内的十进制字节位置）：')
    print('偏移  十六进制  二进制    含义')
    for offset, description in enumerate(descriptions):
        value = user_area[offset]
        print(f'{offset:>4}  {value:02X}        {value:08b}  {description}')

    product_id = int.from_bytes(user_area[payload_start + 1:payload_start + 3], byteorder='big')
    print(f'产品 ID 高低字节组合后：0x{product_id:04X}，十进制 {product_id}')
    print()
    print('每块 4 字节的用户区镜像（相对块号为十六进制，不是芯片物理地址）：')
    used_blocks = (terminator_offset + 1 + BYTES_PER_BLOCK - 1) // BYTES_PER_BLOCK
    for block in range(used_blocks):
        start = block * BYTES_PER_BLOCK
        print(f'  {block:02X}: {user_area[start:start + BYTES_PER_BLOCK].hex(" ").upper()}')
    if used_blocks < USER_BLOCK_COUNT:
        print(f'  {used_blocks:02X}～{USER_BLOCK_COUNT - 1:02X}: 全部补 00')


def main() -> None:
    """演示孙悟空玩偶，并对比卡片、球的类型名称长度变化。"""
    # 修改这里可以生成不同产品；唐僧玩偶 ID=1，孙悟空玩偶 ID=2。
    category = 'toy'
    product_id = 2
    explain_user_area(build_user_area(category, product_id))

    print()
    print('其他类别示例（产品 ID 同为 2，具体含义由各类别的产品表定义）：')
    for other_category in ('card', 'ball'):
        user_area = build_user_area(other_category, product_id)
        end = 2 + user_area[1] + 1
        print(f'  {DOMAIN}:{other_category}: {user_area[:end].hex(" ").upper()}')
    print('card/ball 比 toy 多一个字符，所以类型长度和 NDEF 消息长度也都增加 1。')


if __name__ == '__main__':
    main()
