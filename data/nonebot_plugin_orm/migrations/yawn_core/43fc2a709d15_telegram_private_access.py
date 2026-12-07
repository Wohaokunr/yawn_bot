"""Record per-bot Telegram /start and revocation state."""

import sqlalchemy as sa
from alembic import op

revision = "43fc2a709d15"
down_revision = "e3f71a862dc9"
branch_labels = None
depends_on = None

_TABLE = "yawn_core_telegramprivateaccess"


def upgrade(name: str = "") -> None:
    if not name:
        op.create_table(
            _TABLE,
            sa.Column("bot_id", sa.BigInteger(), nullable=False),
            sa.Column("user_id", sa.BigInteger(), nullable=False),
            sa.Column("started_at", sa.BigInteger(), nullable=True),
            sa.Column("blocked_at", sa.BigInteger(), nullable=True),
            sa.Column(
                "revoked", sa.Boolean(), server_default=sa.false(), nullable=False
            ),
            sa.PrimaryKeyConstraint("bot_id", "user_id"),
        )


def downgrade(name: str = "") -> None:
    if name:
        return
    if op.get_bind().scalar(
        sa.select(sa.literal(1)).select_from(sa.table(_TABLE)).limit(1)
    ):
        msg = "请先导出并清理 Telegram 私聊开通/撤销记录，避免回退时丢失授权状态"
        raise RuntimeError(msg)
    op.drop_table(_TABLE)
