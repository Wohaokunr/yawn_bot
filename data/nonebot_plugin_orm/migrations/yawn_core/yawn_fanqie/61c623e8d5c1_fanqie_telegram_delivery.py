"""Bind Telegram jobs to their original native bot and requester."""

import sqlalchemy as sa
from alembic import op

revision = "61c623e8d5c1"
down_revision = "7a8b9c0d1e2f"
branch_labels = None
depends_on = None

_TABLE = "yawn_fanqie_fanqiejob"


def upgrade(name: str = "") -> None:
    if not name:
        op.add_column(
            _TABLE, sa.Column("telegram_bot_id", sa.String(32), nullable=True)
        )
        op.add_column(
            _TABLE, sa.Column("telegram_user_id", sa.String(32), nullable=True)
        )


def downgrade(name: str = "") -> None:
    if name:
        return
    jobs = sa.table(_TABLE, sa.column("telegram_bot_id"), sa.column("telegram_user_id"))
    if op.get_bind().scalar(
        sa.select(sa.literal(1))
        .select_from(jobs)
        .where(
            sa.or_(
                jobs.c.telegram_bot_id.is_not(None),
                jobs.c.telegram_user_id.is_not(None),
            )
        )
        .limit(1)
    ):
        msg = "请先归档 Telegram 任务，避免降级后把任务当作 QQ 投递"
        raise RuntimeError(msg)
    op.drop_column(_TABLE, "telegram_user_id")
    op.drop_column(_TABLE, "telegram_bot_id")
