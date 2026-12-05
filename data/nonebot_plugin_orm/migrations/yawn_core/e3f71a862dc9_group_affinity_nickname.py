"""Telegram group-only public affinity nickname.

Revision ID: e3f71a862dc9
Revises: b591de306f24
"""

import sqlalchemy as sa
from alembic import op

revision = "e3f71a862dc9"
down_revision = "b591de306f24"
branch_labels = None
depends_on = None

_TABLE = "yawn_core_usergroup"
_COLUMN = "group_affinity_nickname"


def upgrade(name: str = "") -> None:
    if not name:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(12), nullable=True))


def downgrade(name: str = "") -> None:
    if name:
        return
    membership = sa.table(_TABLE, sa.column(_COLUMN))
    if (
        op.get_bind()
        .execute(
            sa.select(sa.literal(1))
            .select_from(membership)
            .where(membership.c.group_affinity_nickname.is_not(None))
            .limit(1)
        )
        .scalar()
    ):
        msg = "仍有本群专属称呼，不能直接回退"
        raise RuntimeError(msg)
    # Native DROP COLUMN preserves memberships and inbound foreign keys.
    op.drop_column(_TABLE, _COLUMN)
