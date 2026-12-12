"""Commit a pending personal inventory projection alongside a points debit."""

import sqlalchemy as sa
from alembic import op

revision = "f19483a0d2fc"
down_revision = "d1824f96ab33"
branch_labels = None
depends_on = None

_TABLE = "yawn_core_botuser"


def upgrade(name: str = "") -> None:
    if name:
        return
    op.add_column(_TABLE, sa.Column("pending_affinity", sa.Text(), nullable=True))


def downgrade(name: str = "") -> None:
    if name:
        return
    table = sa.table(_TABLE, sa.column("pending_affinity"))
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # Python's legacy SQLite driver need not BEGIN for a SELECT or DDL.
        # Acquire a writer reservation without changing a row so no in-flight
        # projection can commit between the check and DROP COLUMN.
        bind.execute(table.update().where(sa.false()).values(pending_affinity=None))
    pending = sa.select(1).where(table.c.pending_affinity.is_not(None)).limit(1)
    if bind.scalar(pending):
        msg = "仍有待同步的好感记录，不能直接回退"
        raise RuntimeError(msg)
    # Native SQLite DROP COLUMN, never recreate a parent with cascading children.
    op.drop_column(_TABLE, "pending_affinity")
