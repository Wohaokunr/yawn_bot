"""Telegram group-local gift receipts

Revision ID: b591de306f24
Revises: a61d902ecf37
"""

import sqlalchemy as sa
from alembic import op

revision = "b591de306f24"
down_revision = "a61d902ecf37"
branch_labels = None
depends_on = None

_TABLE = "yawn_core_groupgiftreceipt"


def upgrade(name: str = "") -> None:
    if name:
        return
    op.create_table(
        _TABLE,
        sa.Column("group_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("gift_key", sa.String(24), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("cost", sa.Integer(), nullable=False),
        sa.Column("gain", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("group_id", "message_id"),
        sa.ForeignKeyConstraint(
            ["group_id", "user_id"],
            ["yawn_core_usergroup.group_id", "yawn_core_usergroup.user_id"],
            name="fk_group_gift_member",
            ondelete="CASCADE",
        ),
        info={"bind_key": "yawn_core"},
    )
    op.create_index("ix_group_gift_member_day", _TABLE, ["group_id", "user_id", "day"])


def downgrade(name: str = "") -> None:
    if name:
        return
    if op.get_bind().scalar(sa.text(f"SELECT 1 FROM {_TABLE} LIMIT 1")):
        raise RuntimeError(
            "本群礼物已有处理凭证，不能直接回退；请从升级前的一致性备份恢复。"
        )
    op.drop_table(_TABLE)
