"""Keep existing group relations intact and isolate native recipients."""

import sqlalchemy as sa
from alembic import op

revision = "d1824f96ab33"
down_revision = "43fc2a709d15"
branch_labels = None
depends_on = None

_TABLE = "yawn_core_agentrelation"
_UNIQUE = "uq_agent_relation_edge"
_OLD = ("group_id", "subject_user_id", "object_user_id", "relation_type")
_NEW = (*_OLD[:3], "receiver_bot_id", _OLD[3])


def upgrade(name: str = "") -> None:
    if name:
        return
    with op.batch_alter_table(_TABLE) as table:
        table.add_column(
            sa.Column(
                "receiver_bot_id", sa.BigInteger(), server_default="0", nullable=False
            )
        )
        table.drop_constraint(_UNIQUE, type_="unique")
        table.create_unique_constraint(_UNIQUE, _NEW)


def downgrade(name: str = "") -> None:
    if name:
        return
    # Dropping provenance cannot safely merge distinct Bots' edges, even if
    # SQLite happens to find no collision at the time of the downgrade.
    table = sa.table(_TABLE, sa.column("receiver_bot_id"))
    if op.get_bind().scalar(sa.select(1).where(table.c.receiver_bot_id != 0).limit(1)):
        msg = "请先导出并移除已标记接收 Bot 的关系记录，不能直接回退"
        raise RuntimeError(msg)
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_constraint(_UNIQUE, type_="unique")
        batch.create_unique_constraint(_UNIQUE, _OLD)
        batch.drop_column("receiver_bot_id")
