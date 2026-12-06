"""把命令里的平台身份映射到功能开关所用的内部主键。"""

from typing import TYPE_CHECKING

from nonebot.exception import SkippedException
from sqlalchemy import select

from .data_models.bot_group import BotGroup
from .data_models.bot_user import BotUser
from .platform.event_access import command_actor
from .platform.identity import Platform

if TYPE_CHECKING:
    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy.ext.asyncio import AsyncSession

    from .platform.command import CommandActor


def require_command_actor(event: object) -> "CommandActor":
    actor = command_actor(event)
    if actor is None:
        raise SkippedException
    return actor


async def command_storage_ids(
    actor: "CommandActor", session: "AsyncSession | async_scoped_session"
) -> tuple[int, int | None]:
    """QQ 保留旧号；其他平台找不到映射就停止，不以裸 ID 查权限。"""
    if actor.sender.platform is Platform.QQ:
        return (
            int(actor.sender.platform_id),
            int(actor.chat.platform_id) if actor.scope == "group" else None,
        )
    user_id = await session.scalar(
        select(BotUser.user_id).where(
            BotUser.platform == actor.sender.platform.value,
            BotUser.platform_id == actor.sender.platform_id,
        )
    )
    if user_id is None:
        raise SkippedException
    if actor.scope == "private":
        return user_id, None
    group_id = await session.scalar(
        select(BotGroup.group_id).where(
            BotGroup.platform == actor.chat.platform.value,
            BotGroup.platform_id == actor.chat.platform_id,
        )
    )
    if group_id is None:
        raise SkippedException
    return user_id, group_id
