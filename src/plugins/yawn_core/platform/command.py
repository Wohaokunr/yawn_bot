"""平台无关的命令上下文：身份决定作用域，角色由可信适配器提供。"""

from dataclasses import dataclass
from enum import Enum
from typing import Literal

from .identity import ChatIdentity, IdentityKind

ChatScope = Literal["group", "private"]


class GroupRole(str, Enum):
    MEMBER = "member"
    ADMIN = "admin"
    OWNER = "owner"


@dataclass(frozen=True, slots=True)
class CommandActor:
    sender: ChatIdentity
    chat: ChatIdentity
    group_role: GroupRole = GroupRole.MEMBER

    def __post_init__(self) -> None:
        if self.sender.kind is not IdentityKind.USER:
            msg = "命令发送者必须是用户"
            raise ValueError(msg)
        if self.sender.platform is not self.chat.platform:
            msg = "命令发送者与会话必须同平台"
            raise ValueError(msg)
        if self.chat.kind is IdentityKind.USER and (
            self.chat != self.sender or self.group_role is not GroupRole.MEMBER
        ):
            msg = "私聊必须来自发送者本身，且没有群管理角色"
            raise ValueError(msg)

    @property
    def scope(self) -> ChatScope:
        return "group" if self.chat.kind is IdentityKind.GROUP else "private"

    @property
    def is_group_admin(self) -> bool:
        return self.scope == "group" and (
            self.group_role is GroupRole.OWNER or self.group_role is GroupRole.ADMIN
        )
