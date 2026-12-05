"""给用户和群补上平台身份。

``user_id`` / ``group_id`` 继续做内部主键，存量行的值不变，外键不用改写。
新增 ``platform``（回填 ``qq``）和 ``platform_id``（平台内 ID 的十进制原文）。
二者唯一。QQ 与 Telegram 因此可以有相同的数字，却不是同一行。

好感个人文件从 ``users/<QQ>.json`` 挪到 ``users/qq/<QQ>.json``。目录由
``AFFINITY_DATA_DIR`` 决定，缺省是 ``data/affinity``。没有这个目录时跳过。

Revision ID: c4a1d3e5b7f9
Revises: f6b8d0a2c4e6, a1c4e8b6d902
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "c4a1d3e5b7f9"
down_revision: str | Sequence[str] | None = ("f6b8d0a2c4e6", "a1c4e8b6d902")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = (
    ("yawn_core_botuser", "user_id", "uq_botuser_platform_identity"),
    ("yawn_core_botgroup", "group_id", "uq_botgroup_platform_identity"),
)


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {item["name"] for item in inspector.get_columns(table)}


def _relocate_affinity(*, forward: bool) -> None:
    from src.plugins.yawn_core.affinity_files import relocate_affinity_user_files

    relocate_affinity_user_files(forward=forward)


def _assert_qq_only(table: str) -> None:
    count = (
        op.get_bind()
        .execute(sa.text(f"SELECT COUNT(*) FROM {table} WHERE platform != 'qq'"))
        .scalar_one()
    )
    if count:
        msg = f"{table} 含有非 QQ 身份，不能回退这条迁移"
        raise RuntimeError(msg)


def upgrade(name: str = "") -> None:
    if name:
        return
    for table, id_column, constraint in _TABLES:
        columns = _columns(table)
        if not columns or "platform" in columns:
            continue
        with op.batch_alter_table(table) as batch:
            batch.add_column(
                sa.Column(
                    "platform",
                    sa.String(length=16),
                    nullable=False,
                    server_default="qq",
                )
            )
            batch.add_column(
                sa.Column("platform_id", sa.String(length=64), nullable=True)
            )
        op.execute(
            sa.text(
                f"UPDATE {table} SET platform_id = CAST({id_column} AS TEXT) "
                "WHERE platform_id IS NULL"
            )
        )
        with op.batch_alter_table(table) as batch:
            batch.alter_column(
                "platform_id",
                existing_type=sa.String(length=64),
                nullable=False,
            )
            batch.create_unique_constraint(constraint, ["platform", "platform_id"])
    _relocate_affinity(forward=True)


def downgrade(name: str = "") -> None:
    if name:
        return
    # SQLite 批量改表会创建临时表。先检查所有身份，避免在拒绝回退前留下 DDL。
    platform_tables = [
        (table, constraint)
        for table, _id_column, constraint in _TABLES
        if "platform" in _columns(table)
    ]
    for table, _constraint in platform_tables:
        _assert_qq_only(table)
    for table, constraint in platform_tables:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(constraint, type_="unique")
            batch.drop_column("platform_id")
            batch.drop_column("platform")
    _relocate_affinity(forward=False)
