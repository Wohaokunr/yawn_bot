"""group-local check-in quest claim receipts

Revision ID: a61d902ecf37
Revises: c4a1d3e5b7f9
"""

import sqlalchemy as sa
from alembic import op

revision = "a61d902ecf37"
down_revision = "c4a1d3e5b7f9"
branch_labels = None
depends_on = None

_TABLE = "yawn_core_groupquestclaim"


def upgrade(name: str = "") -> None:
    if name:
        return
    op.create_table(
        _TABLE,
        sa.Column("group_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("quest_key", sa.String(length=32), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("reward_points", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("group_id", "user_id", "quest_key", "period_start"),
        sa.ForeignKeyConstraint(
            ["group_id", "user_id"],
            ["yawn_core_usergroup.group_id", "yawn_core_usergroup.user_id"],
            name="fk_group_quest_claim_member",
            ondelete="CASCADE",
        ),
        info={"bind_key": "yawn_core"},
    )


def downgrade(name: str = "") -> None:
    if name:
        return
    # 删除已支付的凭证会让再次升级后的用户重复领取，不能仅回退 schema。
    if op.get_bind().scalar(sa.text(f"SELECT 1 FROM {_TABLE} LIMIT 1")):
        raise RuntimeError("本群任务已有领取记录，不能直接回退；请从升级前的一致性备份恢复。")
    op.drop_table(_TABLE)
