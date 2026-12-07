"""Admin controls for existing Telegram private access records."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from nonebot_plugin_orm import get_session
from pydantic import BaseModel
from sqlalchemy import select

from src.plugins.yawn_core.data_models.telegram_private_access import (
    TelegramPrivateAccess,
)
from src.plugins.yawn_core.telegram_private_access import (
    telegram_private_access_enabled,
)

from .config import API_PATH
from .deps import AdminReadSession, AdminWriteSession, ok

router = APIRouter(prefix=API_PATH)
_PAGE_SIZE = 50


class TelegramPrivateAccessPatch(BaseModel):
    revoked: bool


def _view(row: TelegramPrivateAccess) -> dict[str, Any]:
    return {
        "botId": str(row.bot_id),
        "userId": str(row.user_id),
        "startedAt": row.started_at,
        "blockedAt": row.blocked_at,
        "revoked": row.revoked,
        "active": row.active,
    }


@router.get("/telegram-private-access")
async def list_telegram_private_access(
    _admin: AdminReadSession,
    bot_id: Annotated[int | None, Query(gt=0)] = None,
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
) -> dict[str, Any]:
    query = select(TelegramPrivateAccess).where(
        TelegramPrivateAccess.started_at.is_not(None)
    )
    if bot_id is not None:
        query = query.where(TelegramPrivateAccess.bot_id == bot_id)
    query = (
        query.order_by(
            TelegramPrivateAccess.started_at.desc(),
            TelegramPrivateAccess.bot_id,
            TelegramPrivateAccess.user_id,
        )
        .offset((page - 1) * _PAGE_SIZE)
        .limit(_PAGE_SIZE + 1)
    )
    async with get_session() as db:
        rows = (await db.scalars(query)).all()
        return ok(
            {
                "enabled": telegram_private_access_enabled(),
                "items": [_view(row) for row in rows[:_PAGE_SIZE]],
                "hasMore": len(rows) > _PAGE_SIZE,
            }
        )


@router.patch("/telegram-private-access/{bot_id}/{user_id}")
async def set_telegram_private_access(
    bot_id: int,
    user_id: int,
    body: TelegramPrivateAccessPatch,
    _admin: AdminWriteSession,
) -> dict[str, Any]:
    async with get_session() as db:
        row = await db.get(TelegramPrivateAccess, (bot_id, user_id))
        if row is None or row.started_at is None:
            raise HTTPException(404, "没有这条 Telegram 私聊授权")
        row.revoked = body.revoked
        payload = _view(row)
        await db.commit()
    return ok(payload)
