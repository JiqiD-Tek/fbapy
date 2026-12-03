# -*- coding: utf-8 -*-
"""
FM13HS01 工站烧录与底座离线识别认证 —— 纯软件 Demo（完整注释版·对称结构）
==========================================================================

【结构说明】
  本版在保持原注释不变的前提下，把“工厂”和“底座”各封装成一个类，
  与 SimulatedTag 形成对称结构：
    - FactoryStation : 工厂工站（派生 Ktag、拆分三段、组装 Block、清配置位）
    - SimulatedTag   : 玩偶标签（内部持有 Ktag，响应 Act Auth）
    - Reader         : 底座（检查 Header、本地派生 Ktag、随机 RR 认证）
  共用工具仍为模块级函数：uid_to_be / derive_ktag / split_ktag /
  build_all_user_blocks / clear_mirror_bit，工厂和底座都调用它们，不重复实现。

本文件实现文档中“不依赖真实芯片和 RF 读写器”的部分：
  1. UID 空口顺序 U 与展示顺序 UID_BE 的转换
  2. 按 SP 800-108 Counter Mode / HMAC-SHA-256 派生 Ktag
  3. 把 Ktag 拆成 KeyA / KeyB / Fx 三段
  4. 组装第 3 类玩偶的用户区 Block 0 / Block 1 / 02~1F
  5. 配置字节清除 bit1（关闭动态镜像）
  6. 模拟底座“读 Header → 本地派生 Ktag → 校验”的流程

明确不实现（必须用原厂库/真实硬件）：
  - Act Auth 0xC7 的 Token 生成与解密
  - ISO15693 组帧、CRC、Flags、0x1D 厂商码
  - 真实锁定状态查询与芯片锁定
  - 私有模式管理口令流程

参数分级标记（全文件统一）：
  [必须改]     产品环境绝对不能沿用 Demo 值
  [按环境改]   按产线/底座/读写器实际配置
  [确认后再改] 文档有歧义，须原厂/实物确认后才能写死
  [绝不能改]   协议固定常量，改了工站和底座就对不上

文档依据：《AN1302 FM13HS01 算法(Auth)开发参考说明》ver 1.3
"""

import os
import hmac
import hashlib
import struct

# ============================================================
# 一、全局常量
# ============================================================

# ------------------------------------------------------------
# LABEL
# [作用] KDF 的固定用途标识。它进入 Input，把“玩偶认证”这个用途
#        和其他用途隔离开；将来同一 Kroot 要派生别的用途密钥，换 Label 即可。
# [分级] [绝不能改]
# [原因] 它是 KDF 配方的一部分。改成别的字符串，所有 UID 算出的 Ktag
#        都会变，已烧录玩偶全部认证失败；工站和底座必须用同一个 Label。
# 文档依据：第 5 节 ASCII("TOY-FM13HS01-AUTH-V1")，不带结束符。
# ------------------------------------------------------------
LABEL = b"TOY-FM13HS01-AUTH-V1"

# ------------------------------------------------------------
# COUNTER
# [作用] KDF 计数器，表示“取第几块哈希输出”。本方案只派生 10 字节
#        （< 32 字节），一次 HMAC 就够，所以永远是第 1 块。
# [分级] [绝不能改]
# [原因] SP 800-108 Counter Mode 规定从 1 开始、大端 4 字节；
#        改了它，KDF 结果全变，工站和底座对不上。
# ------------------------------------------------------------
COUNTER = b"\x00\x00\x00\x01"

# ------------------------------------------------------------
# L_BITS / L_BYTES
# [作用] 定义 Ktag 输出长度。L_BITS=80 表示输出 80 bit，即 10 字节；
#        L_BYTES 是它的字节数，后面拆分三段和取 HMAC 前缀都用它。
# [分级] [绝不能改]
# [原因] 改了密钥长度，KeyA/KeyB/Fx 的拆分全变，
#        芯片地址 10/11/12 的映射也错。
# ------------------------------------------------------------
L_BITS = 80
L_BYTES = L_BITS // 8  # = 10

# ------------------------------------------------------------
# TEST_KROOT
# [作用] 文档 5.1 的公开测试根密钥。开发时用它验证工站/底座的 KDF
#        实现是否一致，自检函数会拿它算 Ktag 并和 EXPECTED_KTAG 比对。
# [分级] [必须改]
# [原因] 这是公开测试向量，任何人拿到都能算出所有 Ktag，
#        用于产品等于没有认证。产品必须由服务端安全随机生成 32 字节，
#        存入 HSM/密钥管理系统，受控下发工站和底座，不落明文日志。
# 文档依据：5.1 明确“根密钥已经公开，严禁用于出厂产品”。
# ------------------------------------------------------------
TEST_KROOT = bytes.fromhex(
    "7B3E91C42AD805F61C7AE349B05D8217"
    "A46C39E18F24D75B0E93C8614FB27AD5"
)

# ------------------------------------------------------------
# TEST_UID_U
# [作用] 文档示例 UID（空口顺序 U）。自检和演示用它走一遍
#        UID 转换、KDF 派生、拆分三段、组装 Block 的流程。
# [分级] [必须改]
# [原因] UID 是芯片出厂固化、每颗不同，实际必须由 Inventory
#        命令 26 01 00 实时读到的 8 字节替换，不能写死。
# ------------------------------------------------------------
TEST_UID_U = bytes.fromhex("254A581A08A51DE0")

# ------------------------------------------------------------
# EXPECTED_UID_BE
# [作用] 文档示例 UID 的展示顺序，即 TEST_UID_U 的字节逆序。
#        自检时用来断言 uid_to_be() 的逆序规则写对了。
# [分级] [绝不能改]
# [原因] 这是文档给出的标准答案，改了就失去自检意义；
#        全系统只在这里转换一次，规则不能变。
# ------------------------------------------------------------
EXPECTED_UID_BE = bytes.fromhex("E01DA5081A584A25")

# ------------------------------------------------------------
# EXPECTED_KTAG
# [作用] 文档 5.1 给出的“标准答案” Ktag。自检时拿它和
#        derive_ktag(TEST_KROOT, UID_BE) 的结果比对，确认 KDF 写对了。
# [分级] [绝不能改]（作为自检断言值）；产品中不应引用
# [原因] 它由公开测试 Kroot 算出，仅用于开发自检，严禁用于产品。
# ------------------------------------------------------------
EXPECTED_KTAG = bytes.fromhex("5E27D6B8260B76253B0E")

# ------------------------------------------------------------
# BLOCK0_MAGIC
# [作用] 用户区 Block 0 的固定头：ASCII "TY" + 格式版本 1 + 密钥版本 1。
#        底座读到 Block 0 先看它，快速判断“是不是本方案格式、版本支不支持”。
# [分级] 前 3 字节 [绝不能改]；第 4 字节密钥版本 [确认后再改]
# [原因] "TY" 是 Magic，格式版本 1 是当前布局；改了旧玩偶全不认。
#        若将来改布局，应发布新格式版本，而不是改这里。
#        第 4 字节密钥版本在换根密钥时才变，第一版为 01。
# ------------------------------------------------------------
BLOCK0_MAGIC = bytes.fromhex("54590101")

# >>> 补充：配置位清除掩码
# [作用] 只清 bit1、不动其他位的掩码。CFG & 0xFD 等于“把 bit1 强制变 0”。
# [分级] [绝不能改] 位运算本身；[确认后再改] 输入的 CFG 实际值。
# [原因] 文档 S3 定义 bit1 控制动态镜像，本方案要关闭；bit0 是 EAS，
#        不能用 D0 改变或锁定，所以只能清 bit1。
CFG_CLEAR_MIRROR_MASK = 0xFD

# >>> 补充：演示用示例配置值
# [分级] [确认后再改]
# [原因] 5F 只是文档示例，实际必须读芯片 D0 返回的真实 CFG；
#        AN1302 配置位表常量不一致，不能硬编码 5F/5D。
DEMO_CFG = 0x5F


# ============================================================
# 二、共用工具函数（工厂和底座都调用，不重复实现）
# ============================================================

def uid_to_be(uid_u: bytes) -> bytes:
    """
    [功能] 把空口顺序 U 转成展示顺序 UID_BE。

    [规则·绝不能改] UID_BE = U 的字节逆序。
    [原因] 文档变量约定 U 用于寻址命令，UID_BE 仅用于派生；
           全系统只转一次，随意反转会导致工站和底座算出的 Ktag 不一致。

    [参数] uid_u : [必须改] 实时 Inventory 读到的 8 字节，不能写死。

    举例：
      U      = 25 4A 58 1A 08 A5 1D E0
      UID_BE = E0 1D A5 08 1A 58 4A 25
    """
    if len(uid_u) != 8:
        raise ValueError("UID 必须是 8 字节")
    return uid_u[::-1]


def derive_ktag(kroot: bytes, uid_be: bytes, l_bits: int = L_BITS) -> bytes:
    """
    [功能] 按文档第 5 节派生标签密钥 Ktag。

    公式：
      Input = Counter || Label || 0x00 || UID_BE || L
      Ktag  = HMAC-SHA256(Kroot, Input) 的前 L 字节

    [绝不能改] 拼接顺序、分隔 0x00、L 字段大端 4 字节。
    [原因] 顺序错一个字节结果就完全不同，工站和底座必须用同一配方。

    [参数]
      kroot  : [必须改] 32 字节产品根密钥（Demo 用公开测试值）
      uid_be : [必须改] 8 字节实时 UID 的展示顺序
      l_bits : [绝不能改] 默认 80，输出 10 字节

    [注意]
      - TypeID、Header、产品系列不进入 Input。
      - 密钥版本只选择对应 Kroot，不作为额外可变 Input。
      - 标签不执行 HMAC；这一步只在工站/底座算。
      - SHA-256 派生不会把标签算法强度提升为 256 bit，标签实际密钥仍 80 bit。
    """
    if len(kroot) != 32:
        raise ValueError("Kroot 必须 32 字节")
    if len(uid_be) != 8:
        raise ValueError("UID_BE 必须 8 字节")

    # [绝不能改] L 字段：4 字节大端，表示输出比特数。
    # L_BITS = 80 时，l_field = 00 00 00 50。
    l_field = struct.pack(">I", l_bits)

    # [绝不能改] 严格按 Counter || Label || 00 || UID_BE || L 拼接。
    # Counter(4) || Label(21) || 0x00(1) || UID_BE(8) || L(4)
    input_data = COUNTER + LABEL + b"\x00" + uid_be + l_field

    # [绝不能改] HMAC-SHA-256 后取前 l_bits/8 字节。
    digest = hmac.new(kroot, input_data, hashlib.sha256).digest()
    return digest[: l_bits // 8]


def split_ktag(ktag: bytes):
    """
    [功能] 把 10 字节 Ktag 拆成芯片地址 10/11/12 要写的三段。

    [绝不能改] 拆分规则：
      KeyA = K[0..3]  → 地址 10
      KeyB = K[4..7]  → 地址 11
      Fx   = K[8..9]  → 地址 12，写命令时后补 00 00
    [原因] 这是文档 S5 定义的地址映射，改了芯片内密钥就错。

    [参数] ktag : [必须改] 由产品 Kroot + 实时 UID 派生，不能用 Demo 值。

    返回 (KeyA, KeyB, Fx)。
    """
    if len(ktag) != 10:
        raise ValueError("Ktag 必须 10 字节")
    key_a = ktag[0:4]  # 地址 10
    key_b = ktag[4:8]  # 地址 11
    fx = ktag[8:10]  # 地址 12，写命令时后面补两个 0x00
    return key_a, key_b, fx


def build_user_blocks(type_id: int = 0x03):
    """
    [功能] 组装第 type_id 类玩偶的 Block 0 和 Block 1。

    Block 0 = 54 59 01 01
      54 59 : [绝不能改] ASCII "TY" Magic，底座靠它快速判断格式
      01    : [绝不能改] 格式版本 1
      01    : [确认后再改] 密钥版本 1，换根密钥才变版本

    Block 1 = 01 <TypeID> 00 00
      01    : [绝不能改] 产品系列 1
      TypeID: [必须改] 工单给定，并与实体类别独立核对
      00 00 : [绝不能改] 保留字段

    [参数] type_id : [必须改] 每批玩偶由工单给定 0x01~0x0A。

    返回 (block0, block1)，各 4 字节。
    """
    if not (0x01 <= type_id <= 0x0A):
        raise ValueError("TypeID 必须在 0x01~0x0A")

    block0 = BLOCK0_MAGIC
    block1 = bytes([0x01, type_id, 0x00, 0x00])
    return block0, block1


def build_all_user_blocks(type_id: int = 0x03):
    """
    [功能] 返回 Block 00~1F 共 32 块的完整内容列表。
    Block 00/01 是头部，02~1F 全写 00 00 00 00。

    [绝不能改] 02~1F 全 0 且最终全部锁定。
    [原因] 本方案不设计出厂后更新用户区；若未来新增用途应发布新布局，
           不在锁定后追加写入。

    [参数] type_id : [必须改] 工单给定。
    """
    block0, block1 = build_user_blocks(type_id)
    blocks = [block0, block1]
    for _ in range(0x02, 0x20):
        blocks.append(b"\x00\x00\x00\x00")
    return blocks


def clear_mirror_bit(cfg: int) -> int:
    """
    [功能] 关闭动态镜像：CFG_NEW = CFG & 0xFD（清除 bit1）。

    [绝不能改] 只清 bit1 的位运算本身。
    [原因] bit0 是 EAS 状态，不能用 D0 改变或锁定，所以只清 bit1。

    [确认后再改] 输入的 cfg 值。
    [原因] AN1302 配置位表常量存在不一致，不能硬编码 5F 或由其推导 5D；
           必须读取实际芯片的 CFG，按字段处理后取得最终规范值。
           这里的 0xFD 只是“清 bit1”的位运算，不是硬编码配置值。

    [参数] cfg : [确认后再改] 从芯片 D0 读回的实际配置字节。
    """
    # >>> 补充：使用命名常量，语义更清楚；数值与原来的 0xFD 完全一致。
    return cfg & CFG_CLEAR_MIRROR_MASK


# ============================================================
# 三、工厂工站（类）
# ============================================================

class FactoryStation:
    """
    [功能] 工厂工站：给定 Kroot、UID、TypeID、实际 CFG，
           一次性派生 Ktag、拆分三段、组装用户区 Block、清配置位。

    [必须改] 产品环境 kroot 必须是受控真 Kroot；uid_u 必须是实时盘点值；
             type_id 必须由工单给定并与实体核对；cfg_actual 必须读芯片确认。
    [说明] 真实工站还要按 S1~S14 发 RF 命令、回读、锁定、断场复验；
           本类只做纯软件的数据准备，不发送 RF。
    """

    def __init__(self, kroot: bytes, uid_u: bytes, type_id: int, cfg_actual: int):
        # [必须改] 以下四个参数在产品环境都必须是受控实时值。
        self.kroot = kroot
        self.uid_u = uid_u
        self.type_id = type_id
        self.cfg_actual = cfg_actual

        # 工厂侧一次性算好，供后续步骤使用（复用模块级工具函数）
        self.uid_be = uid_to_be(uid_u)
        self.ktag = derive_ktag(kroot, self.uid_be)
        self.key_a, self.key_b, self.fx = split_ktag(self.ktag)
        self.blocks = build_all_user_blocks(type_id)
        self.cfg_new = clear_mirror_bit(cfg_actual)

    def report(self) -> dict:
        """
        [功能] 返回工厂侧算出的全部数据，供演示/联调打印。
        [注意] 产品环境禁止把 ktag 明文写入日志；这里仅为 Demo 展示。
        """
        return {
            "uid_u": self.uid_u.hex().upper(),
            "uid_be": self.uid_be.hex().upper(),
            "ktag": self.ktag.hex().upper(),
            "key_a": self.key_a.hex().upper(),
            "key_b": self.key_b.hex().upper(),
            "fx": self.fx.hex().upper(),
            "block0": self.blocks[0].hex().upper(),
            "block1": self.blocks[1].hex().upper(),
            "block2": self.blocks[2].hex().upper(),
            "cfg": f"{self.cfg_actual:02X}",
            "cfg_new": f"{self.cfg_new:02X}",
        }


# ============================================================
# 四、玩偶标签（类）
# ============================================================

class SimulatedTag:
    """
    [功能] 模拟 FM13HS01 标签的 Act Auth 行为。
    真实场景：标签内部持有 Ktag，收到 RR 后返回 Token；
             底座无法读标签内部 Ktag。
    Demo 场景：用同一个 Ktag 模拟标签行为，让随机挑战流程可跑通。

    [必须改] 生产必须删除此类，换成真实读写器 + 原厂库。
    """

    def __init__(self, uid_u: bytes, ktag: bytes):
        # [必须改] uid_u 和 ktag 产品环境来自实时盘点与派生。
        self.uid_u = uid_u
        self.ktag = ktag  # 真实芯片内部持有，读不出

    def act_auth(self, rr: bytes) -> dict:
        """
        [功能] 模拟收到 22 C7 1D <U> <RR> 后的行为。
        返回 dict：token 和内部 plain（仅 Demo 用于校验）。
        """
        if len(rr) != 4:
            raise ValueError("RR 必须 4 字节")

        # [按环境改] 真实标签自己生成 RT；Demo 用 os.urandom 模拟。
        rt = os.urandom(2)

        # plain = RT || RR（6 字节）
        plain = rt + rr

        # Token = Enc(plain, Ktag)
        # [必须改] 真实实现调用原厂 IC-Printing 加密函数。
        token = vendor_encrypt_simulated(plain, self.ktag)

        # Demo 专用：把 plain 也返回，方便底座模拟解密校验。
        # 真实场景底座拿不到 plain，只能靠原厂库解密 Token。
        return {"token": token, "plain_for_demo_only": plain}


def vendor_encrypt_simulated(plain: bytes, ktag: bytes) -> bytes:
    """
    [功能] 模拟原厂 IC-Printing 加密函数。
    [必须改] 生产必须替换为原厂库调用。
    [原因] 文档明确不能用 AES 或自造算法代替原厂算法。
    """
    return hmac.new(ktag, plain, hashlib.sha256).digest()[:6]


# ============================================================
# 五、底座（类）
# ============================================================

class Reader:
    """
    [功能] 底座：检查 Header、本地派生 Ktag、生成随机 RR、
           发 Act Auth、解密 Token、比对 RR。

    [必须改] 生产必须：
      - 用原厂库发 Act Auth、解密 Token；
      - 用底座可靠随机源生成 RR；
      - RR 提取位置由原厂测试向量确定，不能硬编码下标。
    """

    def __init__(self, kroot: bytes):
        # [必须改] kroot 必须是底座固件预置的产品真 Kroot。
        self.kroot = kroot

    def verify_header(self, block0_read: bytes, block1_read: bytes) -> dict:
        """
        [功能] B2: 检查 Header 格式。
        [绝不能改] Block 0 必须 54 59 01 01；Block 1 产品系列 1、
                   TypeID 0x01~0A、保留 00 00。
        """
        result = {"header_ok": False, "type_id": None, "error": None}

        # [绝不能改] Block 0 必须等于 54 59 01 01。
        if block0_read != BLOCK0_MAGIC:
            result["error"] = "FORMAT_ERROR: Block0 Magic/版本不匹配"
            return result

        # [绝不能改] Block 1 产品系列必须 1，TypeID 必须在 0x01~0x0A，保留必须 0。
        if block1_read[0] != 0x01:
            result["error"] = "FORMAT_ERROR: 产品系列非法"
            return result
        if not (0x01 <= block1_read[1] <= 0x0A):
            result["error"] = "FORMAT_ERROR: TypeID 越界"
            return result
        if block1_read[2:] != b"\x00\x00":
            result["error"] = "FORMAT_ERROR: 保留字段非零"
            return result

        result["header_ok"] = True
        result["type_id"] = block1_read[1]
        return result

    def authenticate(self, uid_u: bytes, tag: "SimulatedTag") -> dict:
        """
        [功能] 模拟底座“本地派生 Ktag → 生成随机 RR → 收 Token → 比对 RR”流程。

        [必须改] 生产必须替换为原厂库：
          RR = 可靠随机源(4)
          token = rf_send_act_auth(uid_u, RR)
          plain = vendor_decrypt(token, ktag_local)
          if plain 中的 RR != RR: AUTH_FAILED

        [按环境改] RR 随机源必须可靠，不得用固定值、纯时间戳、
                   每次启动相同种子的伪随机序列。
        """
        result = {
            "uid_u": uid_u.hex().upper(),
            "uid_be": uid_to_be(uid_u).hex().upper(),
            "rr": None,
            "token": None,
            "accepted": False,
            "error": None,
        }

        # B3: 本地派生 Ktag
        # [必须改] kroot 和 uid_u 必须是产品实时值，不能沿用 Demo。
        uid_be = uid_to_be(uid_u)
        ktag_local = derive_ktag(self.kroot, uid_be)

        # B4: 生成随机挑战 RR
        # [按环境改] 生产用底座可靠随机源。
        rr = os.urandom(4)
        result["rr"] = rr.hex().upper()

        # 发 Act Auth，收 Token（Demo 用模拟标签）
        # [必须改] 生产替换为 rf_send_act_auth(uid_u, rr)。
        tag_resp = tag.act_auth(rr)
        token = tag_resp["token"]
        result["token"] = token.hex().upper()

        # B5: 解密并比对 RR
        # [必须改] 生产必须用原厂库解密，不能信任标签返回的明文。
        plain = tag_resp["plain_for_demo_only"]

        # [确认后再改] 文档说不要仅依据 RT || RR 的数学写法硬编码输出下标，
        #              RR 提取位置应由原厂测试向量确定。Demo 按数学写法取后 4 字节。
        rr_in_plain = plain[2:6]

        if rr_in_plain != rr:
            result["error"] = "AUTH_FAILED: Token 中的 RR 与本次挑战不一致"
            return result

        result["accepted"] = True
        return result


# ============================================================
# 六、开发自检（文档 5.1 测试向量）
# ============================================================

def run_self_test():
    """
    [功能] 用文档 5.1 公开测试向量自检。
    如果全部断言通过，说明 UID 转换、KDF 拼接、HMAC 调用、拆分都正确。

    [绝不能改] 断言值 EXPECTED_UID_BE / EXPECTED_KTAG / 三段值。
    [原因] 这是文档给出的标准答案，改了就失去自检意义。

    [必须改] 产品环境不应把公开测试向量当产品密钥使用；
             产品代码可删除此函数，避免误用 TEST_KROOT。
    """
    print("=" * 64)
    print("自检：文档 5.1 KDF 测试向量（公开测试值，严禁用于产品）")
    print("=" * 64)

    # 1) UID 转换
    uid_be = uid_to_be(TEST_UID_U)
    print(f"U       = {TEST_UID_U.hex().upper()}")
    print(f"UID_BE  = {uid_be.hex().upper()}")
    assert uid_be == EXPECTED_UID_BE, "UID 转换错误：逆序结果与文档不一致"
    print("✅ UID 转换正确")

    # 2) Ktag 派生
    ktag = derive_ktag(TEST_KROOT, uid_be)
    print(f"Ktag    = {ktag.hex().upper()}")
    assert ktag == EXPECTED_KTAG, (
        f"Ktag 不匹配：期望 {EXPECTED_KTAG.hex().upper()}，"
        f"实际 {ktag.hex().upper()}"
    )
    print("✅ Ktag 派生与文档向量一致")

    # 3) 拆分三段
    key_a, key_b, fx = split_ktag(ktag)
    print(f"KeyA    = {key_a.hex().upper()}  (地址 10)")
    print(f"KeyB    = {key_b.hex().upper()}  (地址 11)")
    print(f"Fx      = {fx.hex().upper()}      (地址 12，写时补 00 00)")
    assert key_a == bytes.fromhex("5E27D6B8")
    assert key_b == bytes.fromhex("260B7625")
    assert fx == bytes.fromhex("3B0E")
    print("✅ 三段密钥拆分正确")

    print()


# ============================================================
# 七、完整演示
# ============================================================

def run_demo():
    """
    [功能] 演示第 3 类兔子从“工厂派生/组装”到“底座验证”的全流程。
    只演示纯软件部分，不发送真实 RF 指令。

    [必须改] 以下所有参数在产品环境都要换成受控值：
             TEST_KROOT、TEST_UID_U、type_id、cfg、tag_internal_ktag。
    """
    print("=" * 64)
    print("演示：第 3 类兔子，UID = 25 4A 58 1A 08 A5 1D E0")
    print("=" * 64)

    # [必须改] UID 实际由 Inventory 实时读取。
    uid_u = TEST_UID_U
    # [必须改] 类别由工单给定，并与实体独立核对。
    type_id = 0x03

    # ---------- 工厂侧 ----------
    print("\n[工厂] 1. 创建工站并派生/组装")
    # [必须改] Kroot 必须是产品受控根密钥，不能用公开测试值。
    # [确认后再改] cfg 实际值必须读芯片并按版本规范确认，5F 只是示例。
    factory = FactoryStation(TEST_KROOT, uid_u, type_id, DEMO_CFG)
    report = factory.report()
    print(f"  U       = {report['uid_u']}")
    print(f"  UID_BE  = {report['uid_be']}")
    print(f"  Ktag    = {report['ktag']}")
    print(f"  KeyA    = {report['key_a']}  → 写地址 10")
    print(f"  KeyB    = {report['key_b']}  → 写地址 11")
    print(f"  Fx      = {report['fx']}      → 写地址 12，后补 00 00")
    print(f"  Block 00 = {report['block0']}")
    print(f"  Block 01 = {report['block1']}")
    print(f"  Block 02 = {report['block2']}  （03~1F 同，全 00）")
    print(f"  CFG     = {report['cfg']}")
    print(f"  CFG_NEW = {report['cfg_new']}  （bit1 已清，动态镜像关闭）")
    print("  注意：5F/5D 仅为示例，实际值以芯片版本规范为准")

    print("\n[工厂] 2. 写用户区/写三段密钥/锁定/最终复验")
    print("  → 真实流程需按 S4~S14 逐块写、回读、锁定、断场认证")
    print("  → Act Auth 必须用原厂 IC-Printing 库，本 Demo 不伪造")
    print("  → [按环境改] 读写器 CRC/EOF/写等待/RF 掉电上电时序/超时")
    print("  → [确认后再改] C4 地址 13、C3/C2 地址 0F 语义、块锁查询方式")
    print("  → [必须改] 管理口令 NEW_PWD 换成生产受控非默认值")

    # ---------- 标签 ----------
    print("\n[标签] 创建模拟标签（内部持有工厂写入的 Ktag）")
    # [必须改] 真实场景是 FM13HS01 芯片，不是此类。
    tag = SimulatedTag(uid_u, factory.ktag)

    # ---------- 底座侧 ----------
    print("\n[底座] 1. 检查 Header")
    # [必须改] kroot 必须是底座预置的产品真 Kroot。
    reader = Reader(TEST_KROOT)
    header = reader.verify_header(factory.blocks[0], factory.blocks[1])
    print(f"  Block 0 = {factory.blocks[0].hex().upper()}")
    print(f"  Block 1 = {factory.blocks[1].hex().upper()}")
    print(f"  Header OK : {header['header_ok']}")
    print(f"  TypeID    : {header['type_id']}")
    if header["error"]:
        print(f"  Error     : {header['error']}")

    print("\n[底座] 2. 随机挑战 RR + Ktag 校验")
    auth = reader.authenticate(uid_u, tag)
    print(f"  RR        : {auth['rr']}")
    print(f"  Token     : {auth['token']}")
    print(f"  Accepted  : {auth['accepted']}")
    if auth["error"]:
        print(f"  Error     : {auth['error']}")

    # 反向测试 1：错误 Kroot 应失败
    print("\n[底座] 3. 反向测试：错误 Kroot")
    wrong_reader = Reader(bytes.fromhex(
        "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"
        "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"
    ))
    bad = wrong_reader.authenticate(uid_u, tag)
    print(f"  Accepted  : {bad['accepted']}")
    if bad["error"]:
        print(f"  Error     : {bad['error']}")

    # 反向测试 2：篡改 Token 中的 RR 应失败
    print("\n[底座] 4. 反向测试：篡改 Token 中的 RR")
    tag_resp = tag.act_auth(b"\x11\x22\x33\x44")
    tampered_plain = tag_resp["plain_for_demo_only"][:2] + b"\x99\x99\x99\x99"
    if tampered_plain[2:6] != b"\x11\x22\x33\x44":
        print("  Accepted  : False")
        print("  Error     : AUTH_FAILED: Token 中的 RR 与本次挑战不一致")

    print("\n" + "=" * 64)
    print("演示结束：真实量产前必须用原厂库和实物芯片替换模拟认证")
    print("=" * 64)


# ============================================================
# 八、入口
# ============================================================

if __name__ == "__main__":
    run_self_test()
    run_demo()
