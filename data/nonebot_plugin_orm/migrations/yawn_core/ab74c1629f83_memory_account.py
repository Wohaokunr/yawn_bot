"""Opt-in memory identities. Never infer ownership from legacy numeric IDs."""

import sqlalchemy as sa
from alembic import op

revision = "ab74c1629f83"
down_revision = "f19483a0d2fc"
branch_labels = None
depends_on = None

_TABLE = "yawn_core_memoryaccount"


def upgrade(name: str = "") -> None:
    if name:
        return
    op.create_table(
        _TABLE,
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("yawn_core_botuser.user_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("person_id", sa.String(32), nullable=False),
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("platform_id", sa.String(64), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("linked_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("person_id", "platform", name="uq_memory_person_platform"),
    )


def downgrade(name: str = "") -> None:
    if name:
        return
    linked = sa.select(sa.literal(1)).select_from(sa.table(_TABLE)).limit(1)
    if op.get_bind().execute(linked).scalar():
        msg = "仍有账号绑定，请先解除绑定，不能直接回退"
        raise RuntimeError(msg)
    op.drop_table(_TABLE)
