"""根据平台身份写入用户、群与成员；原始事件只在适配器边界处理。"""

import asyncio
from collections.abc import Awaitable, Callable

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot.message import event_preprocessor
from nonebot_plugin_orm import async_scoped_session
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from .data_models.bot_group import BotGroup
from .data_models.identity import ensure_group, ensure_user
from .data_models.timeutil import beijing_now
from .data_models.user_group import UserGroup
from .platform.identity import Platform
from .platform.presence import PresenceProfile, lookup_group_name, presence_profile

_MAX_COMMIT_ATTEMPTS = 3
_GroupNameLookup = Callable[[PresenceProfile], Awaitable[str | None]]
_Session = AsyncSession | async_scoped_session


async def _find_group_and_name(
    session: _Session,
    profile: PresenceProfile,
    lookup: _GroupNameLookup | None,
) -> tuple[BotGroup | None, str | None]:
    actor = profile.actor
    if actor.scope != "group" or profile.group_name or lookup is None:
        return None, None
    # 避免先 flush 再等平台 API，把 SQLite 的写锁跨网络持有。
    group = await session.scalar(
        select(BotGroup).where(
            BotGroup.platform == actor.chat.platform.value,
            BotGroup.platform_id == actor.chat.platform_id,
        )
    )
    if group is not None and group.group_name is not None:
        return group, None
    return group, await lookup(profile)


async def _write_presence(
    session: _Session,
    profile: PresenceProfile,
    group_name_lookup: _GroupNameLookup | None,
) -> None:
    actor = profile.actor
    group, looked_up_name = await _find_group_and_name(
        session, profile, group_name_lookup
    )
    user = await ensure_user(session, actor.sender)
    if actor.scope == "group" and group is None:
        group = await ensure_group(session, actor.chat)
    now = beijing_now()
    user.last_interaction_at = now
    if profile.nickname:
        user.nickname = profile.nickname
    if group is None:
        return

    group.last_active_at = now
    if profile.group_name:
        group.group_name = profile.group_name
    elif group.group_name is None and looked_up_name:
        group.group_name = looked_up_name

    member = await session.get(UserGroup, (group.group_id, user.user_id))
    if member is None:
        member = UserGroup(
            group_id=group.group_id,
            user_id=user.user_id,
            first_seen_at=now,
        )
        session.add(member)
    member.last_seen_at = now
    if profile.nickname:
        member.group_nickname = profile.nickname
    member.role = actor.group_role.value
    if profile.title is not None:
        member.title = profile.title
    member.last_role_sync_at = now


async def record_presence(
    session: _Session,
    profile: PresenceProfile,
    *,
    group_name_lookup: _GroupNameLookup | None = None,
) -> None:
    """在一个事务中写入平台身份及成员，冲突时重做整笔事务。"""
    for attempt in range(_MAX_COMMIT_ATTEMPTS):
        try:
            await _write_presence(session, profile, group_name_lookup)
            await session.commit()
        except (IntegrityError, OperationalError):  # noqa: PERF203 - retry whole unit
            await session.rollback()
            if attempt == _MAX_COMMIT_ATTEMPTS - 1:
                actor = profile.actor
                logger.warning(
                    "track_user: 数据库写入失败，已跳过"
                    f"（{actor.sender.platform.value}:{actor.sender.platform_id}）"
                )
                return
            await asyncio.sleep(0.1 * (attempt + 1))
        else:
            return


@event_preprocessor
async def track_user(bot: Bot, event: Event, session: async_scoped_session) -> None:
    from nonebot.adapters.telegram import Bot as TelegramBot

    if isinstance(bot, TelegramBot):
        from .telegram_private import enforce_telegram_private_start

        await enforce_telegram_private_start(bot, event, session)
    if event.get_type() != "message":
        return
    profile = presence_profile(event)
    if profile is None:
        return

    async def from_bot(profile: PresenceProfile) -> str | None:
        return await lookup_group_name(bot, profile)

    group_name_lookup = from_bot if profile.actor.chat.platform is Platform.QQ else None
    await record_presence(session, profile, group_name_lookup=group_name_lookup)
