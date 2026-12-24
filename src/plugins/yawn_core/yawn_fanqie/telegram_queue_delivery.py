"""Native delivery bound to the persisted private Telegram requester."""

# ruff: noqa: TRY003, TRY301
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot import get_bots
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import async_scoped_session, get_session

from src.plugins.yawn_core.data_models.bot_group import BotGroup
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
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
    TelegramRateLimitError,
)
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed
from src.yawn_telegram_adapter import Adapter

from .models import FanqieJob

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


def telegram_group_queue_enabled() -> bool:
    return telegram_queue_enabled() and os.getenv(
        "FANQIE_TELEGRAM_GROUP_QUEUE_ENABLED", "",
    ).strip().lower() in {"1", "true"}


def _bound_bot(target: TelegramQueueTarget) -> Bot | None:
    return next(
        (
            bot for bot in get_bots().values()
            if isinstance(bot, Bot) and bot.self_id == target.bot_id
        ),
        None,
    )


async def telegram_queue_room(
    db: AsyncSession | async_scoped_session,
    target: TelegramQueueTarget, storage_user_id: int, group_id: int,
    *, bot: Bot | None = None,
) -> int | None:
    """Resolve the original opted-in room, and recheck live membership."""
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.member import (
        current_group_member,
    )

    if group_id >= 0 or not telegram_group_queue_enabled():
        return None
    group = await db.get(BotGroup, group_id)
    if (
        group is None or group.platform != Platform.TELEGRAM.value
        or not group.platform_id.startswith("-")
        or not group.platform_id[1:].isascii() or not group.platform_id[1:].isdecimal()
        or len(group.platform_id) > _MAX_NATIVE_ID_CHARS
    ):
        return None
    room = int(group.platform_id)
    bot = bot if bot is not None else _bound_bot(target)
    if (
        bot is None or bot.self_id != target.bot_id
        or not isinstance(bot.adapter, Adapter)
        or not bot.adapter.allows_group_dialogue(bot, room)
        or not await check_feature_permission(storage_user_id, group_id, "fanqie", db)
    ):
        return None
    try:
        member = await current_group_member(bot, room, int(target.user_id))
    except (TelegramAdapterException, TimeoutError):
        return None
    return room if member is not None and not member.user.is_bot else None


async def telegram_queue_allowed(  # noqa: PLR0913 - private plus optional group scope
    db: AsyncSession | async_scoped_session,
    target: TelegramQueueTarget,
    storage_user_id: int,
    *,
    feature: bool = True,
    group_id: int | None = None,
    bot: Bot | None = None,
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
        and (
            group_id is None
            or await telegram_queue_room(
                db, target, storage_user_id, group_id, bot=bot,
            ) is not None
        )
    )


async def send_telegram_job(
    target: TelegramQueueTarget, storage_user_id: int, path: Path, filename: str,
    *, group_id: int | None = None,
) -> None:
    bot = _bound_bot(target)
    if bot is None:
        raise TelegramQueueDeliveryError("任务绑定的 Telegram Bot 暂未连接。")

    async def still_allowed() -> bool:
        async with get_session() as db:
            return await telegram_queue_allowed(
                db, target, storage_user_id, group_id=group_id, bot=bot,
            )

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


async def notify_telegram_queue_room(
    target: TelegramQueueTarget, group_id: int, job_id: int,
) -> None:
    """Report only terminal status to the authorized original room."""
    bot = _bound_bot(target)
    if bot is None or not isinstance(bot.adapter, Adapter):
        return

    async def snapshot() -> tuple[int, str] | None:
        async with get_session() as db:
            job = await db.get(FanqieJob, job_id)
            if (
                job is None or job.group_id != group_id
                or job.telegram_bot_id != target.bot_id
                or job.telegram_user_id != target.user_id
                or not await telegram_queue_allowed(
                    db, target, job.requester_user_id, group_id=group_id, bot=bot,
                )
            ):
                return None
            # Grant above requires a valid Telegram group row with this key.
            group = await db.get(BotGroup, group_id)
            if group is None:
                return None
            if job.status == "completed":
                status = (
                    "已完成，成品已私发给请求者。" if job.send_status == "sent"
                    else "已完成，未确认私聊成品送达。"
                )
            elif job.status == "failed":
                status = "未完成，请请求者在私聊查看。"
            else:
                return None
            return int(group.platform_id), f"番茄任务 #{job_id} {status}"

    if (receipt := await snapshot()) is None:
        return

    async def allowed() -> bool:
        return await snapshot() == receipt

    try:
        await bot.adapter.send_guarded_group_agent_text(
            bot, chat_id=receipt[0], text=receipt[1], before_attempt=allowed,
        )
    except (
        TelegramAdapterException,
        TelegramOutboundAuthorizationError,
        TelegramRateLimitError,
    ):
        return
