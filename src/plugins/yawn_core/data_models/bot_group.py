from datetime import datetime
from typing import TYPE_CHECKING, Optional

from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, String, UniqueConstraint, event, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .identity import stamp_qq_identity
from .timeutil import beijing_now

if TYPE_CHECKING:
    from .user_group import UserGroup


class BotGroup(Model):
    """Bot 认识的群。

    ``group_id`` 是内部主键。存量 QQ 群的 ``group_id`` 仍是原来的群号。
    跨平台身份是 ``platform`` + ``platform_id``。同一个数字的用户和群不是同一个身份。
    """

    __table_args__ = (
        UniqueConstraint(
            "platform",
            "platform_id",
            name="uq_botgroup_platform_identity",
        ),
    )

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="qq", server_default="qq"
    )
    platform_id: Mapped[str] = mapped_column(String(64), nullable=False)

    group_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    first_seen_at: Mapped[datetime] = mapped_column(
        default=beijing_now,
        server_default=func.current_timestamp(),
    )
    last_active_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)

    members: Mapped[list["UserGroup"]] = relationship(
        "UserGroup",
        back_populates="group",
        cascade="all, delete-orphan",
    )


@event.listens_for(BotGroup, "before_insert")
def _stamp_bot_group(_mapper: object, _connection: object, target: BotGroup) -> None:
    stamp_qq_identity(target, "group_id")
