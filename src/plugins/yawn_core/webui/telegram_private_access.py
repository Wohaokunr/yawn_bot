"""Admin controls for existing Telegram private access records."""

import asyncio
import hashlib
import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response
from nonebot_plugin_orm import get_session
from pydantic import BaseModel
from sqlalchemy import String, select

from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.telegram_private_access import (
    TelegramPrivateAccess,
)
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.plugins.yawn_core.telegram_private_access import (
    telegram_private_access_enabled,
    telegram_private_allowed,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
    web_login as telegram_web_login,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agent_identity import (
    resolve_telegram_private_command_actor,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
    TelegramTextHistoryKey,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media_delivery import (
    TelegramPrivateMediaFile,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.pilot_bootstrap import (
    _settings,
    telegram_private_agenda_root,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.sticker_send import (
    load_telegram_sticker_media,
    telegram_private_sticker_root,
)
from src.plugins.yawn_core.yawn_agent.stickers.library import (
    Sticker,
    StickerError,
    approve_scoped_pending_sticker,
    digest_of,
    read_scoped_pending_stickers,
    sniff_image,
)
from src.plugins.yawn_core.yawn_agent.stickers.policy import load_settings

from .config import API_PATH
from .deps import AdminReadSession, AdminWriteSession, ok
from .hub import hub
from .route_models import EntityId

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
    bot_id: Annotated[int | None, Query(gt=0, lt=2**63)] = None,
    directory_id: Annotated[EntityId | None, Query(alias="directoryId")] = None,
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
) -> dict[str, Any]:
    query = (
        select(TelegramPrivateAccess, BotUser.user_id, BotUser.nickname)
        .outerjoin(
            BotUser,
            (BotUser.platform == Platform.TELEGRAM)
            & (BotUser.platform_id == TelegramPrivateAccess.user_id.cast(String)),
        )
        .where(TelegramPrivateAccess.started_at.is_not(None))
    )
    if directory_id is not None:
        query = query.where(BotUser.user_id == directory_id)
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
        rows = (await db.execute(query)).all()
        settings = _settings(os.environ)
        mappings = {
            (entry.bot_id, entry.user_id, entry.storage_user_id)
            for entry in settings.enrollment or ()
        }
        return ok(
            {
                "enabled": telegram_private_access_enabled(),
                "pilot": settings.active,
                "stickerIntake": settings.sticker_intake_enabled,
                "webLogin": telegram_web_login.telegram_space_address() is not None,
                "agenda": telegram_private_agenda_root(os.environ) is not None,
                "items": [
                    {
                        **_view(row),
                        "directoryId": str(uid) if uid is not None else None,
                        "nickname": name,
                        "enrolled": (str(row.bot_id), str(row.user_id), uid)
                        in mappings,
                    }
                    for row, uid, name in rows[:_PAGE_SIZE]
                ],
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
    if body.revoked:
        telegram_web_login.logins.revoke_private_access(bot_id, user_id)
    await hub.notify_change("telegram_private_access")
    return ok(payload)


async def _review_root(bot_id: int, user_id: int) -> Path:
    settings = _settings(os.environ)
    pair = (str(bot_id), str(user_id))
    if not settings.sticker_intake_enabled or pair not in settings.allowed_bot_users:
        raise HTTPException(404, "没有这条 Telegram 表情收藏授权")
    user = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, pair[1])
    async with get_session() as db:
        if not await telegram_private_allowed(db, bot_id, user_id):
            raise HTTPException(404, "没有这条 Telegram 表情收藏授权")
        actor = await resolve_telegram_private_command_actor(
            CommandActor(user, user), db
        )
    if actor is None or not settings.permits_mapping(*pair, actor):
        raise HTTPException(404, "没有这条 Telegram 表情收藏授权")
    root = telegram_private_sticker_root(TelegramTextHistoryKey(bot_id, actor))
    if root is None or settings != _settings(os.environ):
        raise HTTPException(404, "没有这条 Telegram 表情收藏授权")
    return root


def _review_ref(item: Sticker) -> str:
    fields = f"{item.sticker_id}\0{item.file_name}\0{item.sha256}"
    return hashlib.sha256(fields.encode()).hexdigest()


async def _review_item(root: Path, ref: str) -> Sticker:
    items = await asyncio.to_thread(read_scoped_pending_stickers, root)
    item = next((row for row in items if _review_ref(row) == ref), None)
    if item is None:
        raise HTTPException(404, "没有这条待审核表情")
    return item


@router.get("/telegram-private-access/{bot_id}/{user_id}/stickers")
async def telegram_sticker_review_queue(
    bot_id: int, user_id: int, _admin: AdminReadSession
) -> dict[str, Any]:
    root = await _review_root(bot_id, user_id)
    rows = await asyncio.to_thread(read_scoped_pending_stickers, root)
    return ok(
        {
            "platform": "telegram",
            "items": [
                {"ref": _review_ref(item), "name": item.name, "tags": list(item.tags)}
                for item in rows[:_PAGE_SIZE]
            ],
        }
    )


async def _review_media(root: Path, item: Sticker) -> TelegramPrivateMediaFile:
    try:
        media = await asyncio.to_thread(
            load_telegram_sticker_media, root, item, load_settings().max_bytes
        )
    except StickerError:
        raise HTTPException(404, "这个表情不能预览") from None
    if not item.sha256 or digest_of(media.data) != item.sha256:
        raise HTTPException(409, "这个表情的文件已变更")
    return media


@router.get("/telegram-private-access/{bot_id}/{user_id}/stickers/{ref}")
async def telegram_sticker_review_preview(
    bot_id: int, user_id: int, ref: str, _admin: AdminReadSession
) -> Response:
    root = await _review_root(bot_id, user_id)
    item = await _review_item(root, ref)
    media = await _review_media(root, item)
    if (detected := sniff_image(media.data)) is None:
        raise HTTPException(404, "这个表情不能预览")
    return Response(
        media.data,
        media_type=detected[1],
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/telegram-private-access/{bot_id}/{user_id}/stickers/{ref}/approve")
async def approve_telegram_sticker(
    bot_id: int, user_id: int, ref: str, _admin: AdminWriteSession
) -> dict[str, Any]:
    root = await _review_root(bot_id, user_id)
    item = await _review_item(root, ref)
    await _review_media(root, item)
    if await _review_root(bot_id, user_id) != root or not await asyncio.to_thread(
        approve_scoped_pending_sticker, root, item
    ):
        raise HTTPException(409, "表情审核状态已变更，请刷新")
    return ok({"approved": True})
