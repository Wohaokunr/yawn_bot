"""Keep deleted persona IDs from being reassigned to other characters."""

from alembic import op

revision = "a91577cf6ed2"
down_revision = "ab74c1629f83"
branch_labels = None
depends_on = None


def _rebuild(*, autoincrement: bool) -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    with op.batch_alter_table(
        "yawn_core_agentpersonatemplate",
        recreate="always",
        table_kwargs={"sqlite_autoincrement": autoincrement},
    ):
        pass


def upgrade(name: str = "") -> None:
    if not name:
        _rebuild(autoincrement=True)


def downgrade(name: str = "") -> None:
    if not name:
        _rebuild(autoincrement=False)
