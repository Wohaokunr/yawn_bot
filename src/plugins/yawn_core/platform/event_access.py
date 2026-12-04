"""在适配器边界提取命令身份；不根据未知事件上同名字段猜测权限。"""

from functools import singledispatch

from nonebot.adapters.onebot.v11 import (
    GroupMessageEvent,
    MessageSegment,
    PrivateMessageEvent,
)

from .command import CommandActor, GroupRole
from .identity import Platform
from .qq import qq_group, qq_user

_QQ_ROLES = {
    "owner": GroupRole.OWNER,
    "admin": GroupRole.ADMIN,
}


@singledispatch
def command_actor(_event: object) -> CommandActor | None:
    """未注册的事件不参与命令路由或鉴权。"""
    return None


@command_actor.register
def _qq_private(event: PrivateMessageEvent) -> CommandActor:
    sender = qq_user(event.user_id)
    return CommandActor(sender, sender)


@command_actor.register
def _qq_group(event: GroupMessageEvent) -> CommandActor:
    return CommandActor(
        qq_user(event.user_id),
        qq_group(event.group_id),
        _QQ_ROLES.get(event.sender.role or "", GroupRole.MEMBER),
    )


def command_reply_text(actor: CommandActor, text: str) -> str | MessageSegment:
    """QQ 保持纯文本段，不把提示里的 CQ 字符串解析成消息段。"""
    if actor.sender.platform is Platform.QQ:
        return MessageSegment.text(text)
    return text
