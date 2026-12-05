from datetime import date

from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, Date, ForeignKeyConstraint, Index, String
from sqlalchemy.orm import Mapped, mapped_column


class GroupGiftReceipt(Model):
    """Telegram 消息在一个群内唯一。未成交的请求保留零数量，不占用配额。"""

    __table_args__ = (
        ForeignKeyConstraint(
            ["group_id", "user_id"],
            ["yawn_core_usergroup.group_id", "yawn_core_usergroup.user_id"],
            name="fk_group_gift_member",
            ondelete="CASCADE",
        ),
        Index("ix_group_gift_member_day", "group_id", "user_id", "day"),
    )
    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger)
    day: Mapped[date] = mapped_column(Date)
    gift_key: Mapped[str] = mapped_column(String(24))
    quantity: Mapped[int]
    cost: Mapped[int]
    gain: Mapped[int]
