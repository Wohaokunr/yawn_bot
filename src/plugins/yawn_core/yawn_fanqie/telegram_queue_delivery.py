"""Native delivery bound to the persisted private Telegram requester."""

# ruff: noqa: TRY003, TRY301
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot import get_bots
from nonebot.adapters.telegram import Bot
from nonebot_plugin_orm import async_scoped_session, get_session

from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.platform.capabilities import MediaKind
from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.outbound import (
    MediaSizeLimitError,
    OutboundMediaItem,
    OutboundMediaPlan,
)
from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound
from src.plugins.yawn_core.platform.telegram_media import TelegramMediaOutbound
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession


_MAX_NATIVE_ID_CHARS = 18


class TelegramQueueDeliveryError(RuntimeError):
    """Safe, human-readable error for the existing task status."""


def telegram_queue_enabled() -> bool:
    enabled = {"1", "true"}
    return all(
        os.environ.get(name, "").strip().lower() in enabled
        for name in (
            "FANQIE_TELEGRAM_CATALOG_ENABLED",
            "FANQIE_TELEGRAM_DOWNLOAD_ENABLED",
        )
    )


@dataclass(frozen=True, slots=True)
class TelegramQueueTarget:
    bot_id: str
    user_id: str

    def __post_init__(self) -> None:
        if any(
            not val.isascii() or not val.isdecimal() or len(val) > _MAX_NATIVE_ID_CHARS
            for val in (self.bot_id, self.user_id)
        ):
            raise TelegramQueueDeliveryError("Telegram 任务目标无效。")


async def telegram_queue_allowed(
    db: AsyncSession | async_scoped_session,
    target: TelegramQueueTarget,
    storage_user_id: int,
    *,
    feature: bool = True,
) -> bool:
    if not telegram_queue_enabled():
        return False
    actor = await db.get(BotUser, storage_user_id)
    return (
        actor is not None
        and actor.platform == Platform.TELEGRAM.value
        and actor.platform_id == target.user_id
        and await telegram_private_allowed(db, int(target.bot_id), int(target.user_id))
        and (
            not feature
            or await check_feature_permission(storage_user_id, None, "fanqie", db)
        )
    )


async def send_telegram_job(
    target: TelegramQueueTarget, storage_user_id: int, path: Path, filename: str
) -> None:
    bot = next(
        (
            item
            for item in get_bots().values()
            if isinstance(item, Bot) and item.self_id == target.bot_id
        ),
        None,
    )
    if bot is None:
        raise TelegramQueueDeliveryError("任务绑定的 Telegram Bot 暂未连接。")

    async def still_allowed() -> bool:
        async with get_session() as db:
            return await telegram_queue_allowed(db, target, storage_user_id)

    if not await still_allowed():
        raise TelegramQueueDeliveryError("Telegram 私聊授权已变化，未发送。")

    user = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, target.user_id)
    try:
        size = (await asyncio.to_thread(path.stat)).st_size
        plan = OutboundMediaPlan(
            user, (OutboundMediaItem(MediaKind.DOCUMENT, filename, size),)
        )

        def bounded_read() -> bytes:
            with path.open("rb") as stream:
                return stream.read(size + 1)

        data = await asyncio.to_thread(bounded_read)
        if len(data) != size:
            raise TelegramQueueDeliveryError("成品文件已变更，未发送。")
        await TelegramMediaOutbound(bot).send_media(
            plan, (data,), before_attempt=still_allowed
        )
    except MediaSizeLimitError as exc:
        await TelegramTextOutbound(bot).send_guarded_private_text(
            OutboundText(user, f"{exc} 请改用更短的章节范围。"),
            before_attempt=still_allowed,
        )
        raise TelegramQueueDeliveryError(str(exc)) from None
    except TelegramQueueDeliveryError:
        raise
    except Exception:  # noqa: BLE001 - never store addresses or upstream tokens
        raise TelegramQueueDeliveryError(
            "Telegram 文件发送未确认，请先查看私聊，不会自动重发。"
        ) from None
