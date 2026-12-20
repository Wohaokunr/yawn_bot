"""已验证的个人记忆归属。平台的用户主键和权限始终不变。"""

from datetime import datetime

from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .timeutil import beijing_now


class MemoryAccount(Model):
    __table_args__ = (
        UniqueConstraint("person_id", "platform", name="uq_memory_person_platform"),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("yawn_core_botuser.user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    person_id: Mapped[str] = mapped_column(String(32))
    # 记住验证时的平台映射，管理员重映射内部 ID 后不继承旧绑定。
    platform: Mapped[str] = mapped_column(String(16))
    platform_id: Mapped[str] = mapped_column(String(64))
    scope: Mapped[str] = mapped_column(String(16))
    linked_at: Mapped[datetime] = mapped_column(default=beijing_now)
