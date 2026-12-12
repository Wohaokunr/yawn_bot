from datetime import datetime
from typing import TYPE_CHECKING, Optional

from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, String, Text, UniqueConstraint, event, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .identity import stamp_qq_identity
from .timeutil import beijing_now

if TYPE_CHECKING:
    from .user_group import UserGroup


class BotUser(Model):
    """Bot 认识的用户。

    ``user_id`` 是内部主键。存量 QQ 用户的 ``user_id`` 仍是原来的 QQ 号。
    跨平台身份是 ``platform`` + ``platform_id``。
    """

    __table_args__ = (
        UniqueConstraint(
            "platform",
            "platform_id",
            name="uq_botuser_platform_identity",
        ),
    )

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="qq", server_default="qq"
    )
    platform_id: Mapped[str] = mapped_column(String(64), nullable=False)

    nickname: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    first_interaction_at: Mapped[datetime] = mapped_column(
        default=beijing_now,
        server_default=func.current_timestamp(),
    )
    last_interaction_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)

    # 全局好感度
    affinity: Mapped[int] = mapped_column(default=0)

    # Short-lived, authoritative inventory projection. Never load private records
    # as part of ordinary account or group lookups.
    pending_affinity: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, deferred=True, deferred_raiseload=True
    )

    groups: Mapped[list["UserGroup"]] = relationship(
        "UserGroup",
        back_populates="user",
        cascade="all, delete-orphan",
    )


@event.listens_for(BotUser, "before_insert")
def _stamp_bot_user(_mapper: object, _connection: object, target: BotUser) -> None:
    stamp_qq_identity(target, "user_id")
