# -*- coding: UTF-8 -*-
"""
@Project : fbapy
@File    : card.py
@Author  : guhua@jiqid.com
@Date    : 2026/12/10 13:46
"""

import sqlalchemy as sa

from sqlalchemy.orm import Mapped, mapped_column

from backend.common.model import Base, id_key


class CardSeries(Base):
    """云端卡片系列表。"""

    __tablename__ = 'u_card_series'
    __table_args__ = (
        sa.Index('idx_card_series_status_sort', 'status', 'sort'),
        {'comment': '云端卡片系列表'},
    )

    id: Mapped[id_key] = mapped_column(init=False)

    name: Mapped[str] = mapped_column(sa.String(64), index=True, comment='卡片系列名称')
    image_url: Mapped[str | None] = mapped_column(sa.String(512), default=None, comment='卡片系列图片地址')
    description: Mapped[str | None] = mapped_column(sa.String(500), default=None, comment='卡片系列描述')
    status: Mapped[int] = mapped_column(sa.SmallInteger, default=1, index=True, comment='状态：0 禁用，1 启用')
    sort: Mapped[int] = mapped_column(default=0, comment='排序值，越小越靠前')


class Card(Base):
    """云端卡片表。"""

    __tablename__ = 'u_card'
    __table_args__ = (
        sa.Index('idx_card_status_sort', 'status', 'sort'),
        {'comment': '云端卡片表'},
    )

    id: Mapped[id_key] = mapped_column(init=False)

    series_id: Mapped[int | None] = mapped_column(
        sa.BigInteger, sa.ForeignKey('u_card_series.id', ondelete='RESTRICT'),
        default=None, comment='卡片系列 ID',
    )
    name: Mapped[str | None] = mapped_column(sa.String(128), default=None, index=True, comment='卡片名称')
    ndef_bytes: Mapped[bytes | None] = mapped_column(
        sa.LargeBinary(128), default=None, comment='NDEF 有效 TLV 原始字节（含 FE、不含填充零），最大 128 字节',
    )
    color: Mapped[str | None] = mapped_column(sa.String(32), default=None, comment='卡片主题颜色')
    tag: Mapped[str | None] = mapped_column(sa.String(256), default=None, comment='卡片标签')
    avatar_url: Mapped[str | None] = mapped_column(sa.String(512), default=None, comment='卡片图片地址')
    summary: Mapped[str | None] = mapped_column(sa.String(500), default=None, comment='卡片简介')
    opening_audio_urls: Mapped[list[str] | None] = mapped_column(
        sa.JSON, default=None, comment='卡片开场白音频地址列表',
    )

    status: Mapped[int] = mapped_column(sa.SmallInteger, default=1, index=True, comment='状态：0 禁用，1 启用')
    sort: Mapped[int] = mapped_column(default=0, comment='排序值，越小越靠前')
    remark: Mapped[str | None] = mapped_column(sa.String(500), default=None, comment='备注')
