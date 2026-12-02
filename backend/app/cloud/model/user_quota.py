# -*- coding: UTF-8 -*-
"""用户共享额度账户、额度变更和充值流水。"""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from backend.common.model import Base, DataClassBase, DateTimeMixin, TimeZone, id_key


class UserQuota(Base):
    """用户额度账户，供该用户的设备共同使用。"""

    __tablename__ = 'u_user_quota'
    __table_args__ = (
        sa.UniqueConstraint('user_id', name='uq_user_quota_user'),
        sa.CheckConstraint('balance_quantity >= 0', name='ck_user_quota_balance_nonnegative'),
        sa.CheckConstraint('frozen_quantity >= 0', name='ck_user_quota_frozen_nonnegative'),
        sa.CheckConstraint('frozen_quantity <= balance_quantity', name='ck_user_quota_frozen_balance'),
        {'comment': '用户共享额度账户'},
    )

    id: Mapped[id_key] = mapped_column(init=False)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, comment='额度所属用户 ID')
    balance_quantity: Mapped[int] = mapped_column(
        sa.BigInteger, default=0, server_default='0', comment='剩余总额度，包含冻结额度，统一用量单位',
    )
    frozen_quantity: Mapped[int] = mapped_column(
        sa.BigInteger, default=0, server_default='0', comment='已预占但未结算的额度，可用额度为剩余总额度减冻结额度',
    )


class UserQuotaChange(DataClassBase, DateTimeMixin):
    """用户额度变更和使用明细，追加记账，不提供逻辑删除字段。"""

    __tablename__ = 'u_user_quota_change'
    __table_args__ = (
        sa.UniqueConstraint('change_type', 'business_key', name='uq_user_quota_change_business'),
        sa.CheckConstraint('quantity_delta <> 0', name='ck_user_quota_change_delta_nonzero'),
        sa.CheckConstraint('balance_after >= 0', name='ck_user_quota_change_balance_nonnegative'),
        sa.Index('idx_user_quota_change_user_time', 'user_id', 'created_time'),
        sa.Index('idx_user_quota_change_did_time', 'did', 'created_time'),
        {'comment': '用户额度变更及设备使用明细'},
    )

    id: Mapped[id_key] = mapped_column(init=False)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, comment='额度所属用户 ID')
    change_type: Mapped[str] = mapped_column(
        sa.String(16), comment='变更类型：RECHARGE 充值、GRANT 赠送、CHAT 对话消费、STORY 故事消费、REFUND 退款、ADJUST 调整',
    )
    business_key: Mapped[str] = mapped_column(
        sa.String(256), comment='服务端业务幂等标识，如充值订单号、对话事件标识、故事任务标识',
    )
    quantity_delta: Mapped[int] = mapped_column(sa.BigInteger, comment='额度变动量，增加为正、扣减为负，统一用量单位')
    balance_after: Mapped[int] = mapped_column(sa.BigInteger, comment='变更后的剩余总额度，包含冻结额度')
    did: Mapped[str | None] = mapped_column(sa.String(64), default=None, comment='实际使用设备 DID，非设备业务为空')
    asr_seconds: Mapped[int | None] = mapped_column(sa.BigInteger, default=None, comment='本次语音识别时长，秒')
    asr_characters: Mapped[int | None] = mapped_column(sa.BigInteger, default=None, comment='本次识别或输入文本字符数')
    tts_characters: Mapped[int | None] = mapped_column(sa.BigInteger, default=None, comment='本次合成文本字符数')
    remark: Mapped[str | None] = mapped_column(sa.String(500), default=None, comment='额度变更说明')


class UserQuotaRecharge(Base):
    """用户额度充值订单，保存本地订单和微信支付回调状态。"""

    STATUS_PENDING = 'PENDING'
    STATUS_PAID = 'PAID'
    STATUS_CLOSED = 'CLOSED'
    STATUS_REFUNDED = 'REFUNDED'
    STATUS_FAILED = 'FAILED'

    __tablename__ = 'u_user_quota_recharge'
    __table_args__ = (
        sa.CheckConstraint(
            "status IN ('PENDING', 'PAID', 'CLOSED', 'REFUNDED', 'FAILED')",
            name='ck_user_quota_recharge_status',
        ),
        sa.CheckConstraint('amount_fen > 0', name='ck_user_quota_recharge_amount_positive'),
        sa.CheckConstraint('quota_quantity > 0', name='ck_user_quota_recharge_quota_positive'),
        sa.Index('idx_quota_recharge_user_created', 'user_id', 'created_time'),
        sa.Index('idx_quota_recharge_status_created', 'status', 'created_time'),
        sa.Index('idx_quota_recharge_transaction_id', 'transaction_id'),
        {'comment': '用户额度充值订单和微信支付流水'},
    )

    id: Mapped[id_key] = mapped_column(init=False)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, comment='充值用户 ID')
    recharge_no: Mapped[str] = mapped_column(
        sa.String(64), unique=True, comment='本地充值流水号，对外业务幂等标识',
    )
    out_trade_no: Mapped[str] = mapped_column(
        sa.String(64), unique=True, comment='微信商户订单号',
    )

    description: Mapped[str] = mapped_column(sa.String(128), comment='充值商品描述')
    amount_fen: Mapped[int] = mapped_column(sa.BigInteger, comment='支付金额，人民币分')
    quota_quantity: Mapped[int] = mapped_column(sa.BigInteger, comment='支付成功后增加的额度')
    openid: Mapped[str] = mapped_column(sa.String(128), comment='JSAPI 支付用户 openid')
    status: Mapped[str] = mapped_column(
        sa.String(16), default=STATUS_PENDING, server_default=STATUS_PENDING,
        index=True, comment='支付状态：PENDING、PAID、CLOSED、REFUNDED、FAILED',
    )
    prepay_id: Mapped[str | None] = mapped_column(sa.String(128), default=None, comment='微信预支付交易会话标识')
    transaction_id: Mapped[str | None] = mapped_column(
        sa.String(64), default=None, unique=True, comment='微信支付订单号，支付成功回调写入',
    )
    paid_time: Mapped[datetime | None] = mapped_column(
        TimeZone, default=None, comment='本地确认支付成功时间',
    )
    quota_change_id: Mapped[int | None] = mapped_column(
        sa.BigInteger, default=None, unique=True, comment='成功入账对应的额度变更记录 ID',
    )
