"""成员资料的适配器边界，不耦合数据库。"""

from dataclasses import dataclass
from functools import singledispatch

from nonebot import logger
from nonebot.adapters import Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent

from .command import CommandActor
from .event_access import command_actor
from .identity import IdentityKind, Platform


@dataclass(frozen=True, slots=True)
class PresenceProfile:
    actor: CommandActor
    nickname: str | None = None
    title: str | None = None
    group_name: str | None = None


@singledispatch
def presence_profile(event: object) -> PresenceProfile | None:
    """已注册命令事件可跟踪身份；适配器可另行提供昵称和群名。"""
    actor = command_actor(event)
    return PresenceProfile(actor) if actor is not None else None


@presence_profile.register(GroupMessageEvent)
@presence_profile.register(PrivateMessageEvent)
def _qq_presence(event: GroupMessageEvent | PrivateMessageEvent) -> PresenceProfile:
    actor = command_actor(event)
    assert actor is not None
    sender = event.sender
    return PresenceProfile(
        actor=actor,
        nickname=sender.card or sender.nickname,
        title=sender.title if actor.scope == "group" else None,
    )


async def lookup_group_name(bot: Bot, profile: PresenceProfile) -> str | None:
    """仅 QQ 缺少群名时，才向接收该事件的 Bot 查一次群资料。"""
    chat = profile.actor.chat
    if chat.platform is not Platform.QQ or chat.kind is not IdentityKind.GROUP:
        return None
    try:
        info = await bot.call_api("get_group_info", group_id=int(chat.platform_id))
        name = info.get("group_name")
    except Exception:  # noqa: BLE001 - 平台 API 失败不阻止记录成员
        logger.warning(f"无法获取群 {chat.platform_id} 信息")
        return None
    return name if isinstance(name, str) and name else None
