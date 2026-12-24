"""One consent decision for Telegram private messages and outgoing Agent replies."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from sqlalchemy import or_
from sqlalchemy.dialects.sqlite import insert

from .data_models.telegram_private_access import TelegramPrivateAccess

if TYPE_CHECKING:
    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy.ext.asyncio import AsyncSession


def telegram_private_access_enabled() -> bool:
    return os.getenv("YAWN_TELEGRAM_PRIVATE_REQUIRE_START") == "1"


async def telegram_private_allowed(
    db: AsyncSession | async_scoped_session, bot_id: int, user_id: int
) -> bool:
    if not telegram_private_access_enabled():
        return True
    row = await db.get(TelegramPrivateAccess, (bot_id, user_id))
    return row is not None and row.active


async def record_telegram_private_start(
    db: AsyncSession | async_scoped_session, bot_id: int, user_id: int, at: int
) -> bool:
    statement = insert(TelegramPrivateAccess).values(
        bot_id=bot_id, user_id=user_id, started_at=at
    )
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=["bot_id", "user_id"],
            set_={"started_at": at},
            where=(
                TelegramPrivateAccess.revoked.is_(False)
                & or_(
                    TelegramPrivateAccess.started_at.is_(None),
                    TelegramPrivateAccess.started_at < at,
                )
            ),
        )
    )
    await db.commit()
    return await telegram_private_allowed(db, bot_id, user_id)


async def record_telegram_private_block(
    db: AsyncSession | async_scoped_session, bot_id: int, user_id: int, at: int
) -> None:
    statement = insert(TelegramPrivateAccess).values(
        bot_id=bot_id, user_id=user_id, blocked_at=at
    )
    result = await db.execute(
        statement.on_conflict_do_update(
            index_elements=["bot_id", "user_id"],
            set_={"blocked_at": at},
            where=or_(
                TelegramPrivateAccess.blocked_at.is_(None),
                TelegramPrivateAccess.blocked_at < at,
            ),
        ).returning(TelegramPrivateAccess.started_at)
    )
    updated = result.first()
    await db.commit()
    if updated is not None and (updated.started_at is None or updated.started_at <= at):
        from .yawn_agent.adapters.telegram.web_login import logins

        logins.revoke_private_access(bot_id, user_id)
