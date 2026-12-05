from datetime import date

from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, Date, ForeignKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column


class GroupQuestClaim(Model):
    """本群任务领取凭证；同一用户在同群的每项任务每期只能领取一次。"""

    __table_args__ = (
        ForeignKeyConstraint(
            ["group_id", "user_id"],
            ["yawn_core_usergroup.group_id", "yawn_core_usergroup.user_id"],
            name="fk_group_quest_claim_member",
            ondelete="CASCADE",
        ),
    )
    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    quest_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    period_start: Mapped[date] = mapped_column(Date, primary_key=True)
    reward_points: Mapped[int]
