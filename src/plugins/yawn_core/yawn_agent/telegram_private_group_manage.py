"""One explicit private rename over the original group-management policy and audit."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn

from . import group_manage
from .telegram_group_manage import _SWITCH, native_group_role

if TYPE_CHECKING:
    from .agent_bridge import RelayScope
    from .telegram_private_relay import _Relay


@dataclass(slots=True)
class PrivateGroupRename:
    relay: _Relay
    scope: RelayScope

    @property
    def supported_actions(self) -> frozenset[str]:
        return frozenset({"rename"})

    async def access(self) -> group_manage.Access:
        if os.getenv(_SWITCH) != "1" or not group_manage.enabled():
            raise group_manage.ManageError("本群未开放群管代办。")
        auth = await self.relay.access()
        if not auth or auth.scope != self.scope:
            raise group_manage.ManageError("当前群或私聊授权已变更。")
        bot = self.relay.bot
        room = int(self.scope.group.platform_id)
        user = await native_group_role(
            bot, room, int(self.scope.actor.platform_id), "rename"
        )
        role = await native_group_role(bot, room, int(bot.self_id), "rename")
        if not user or not role:
            msg = "你和 Bot 都必须有修改这个群资料的权限。"
            raise group_manage.ManageError(msg)
        access = group_manage.Access(
            self.scope.group_id,
            self.scope.user_id,
            user,
            role,
            group_manage.policy_for(self.scope.group_id, strict=True),
            native=self,
        )
        if reason := group_manage.action_block_reason(access, "rename"):
            raise group_manage.ManageError(reason)
        return access

    async def prepare(self, title: str) -> str:
        _, normalized = await group_manage.describe(
            await self.access(), "rename", {"text": title}, "绑定群"
        )
        return normalized["name"]

    async def execute(self, title: str) -> None:
        await group_manage.execute(
            await self.access(), "rename", {"name": title}, source="telegram_private"
        )

    async def rename(self, title: str) -> None:
        await self.access()
        if not await self.relay.bot.set_chat_title(
            chat_id=int(self.scope.group.platform_id), title=title
        ):
            msg = "Telegram 没有确认群名已修改。"
            raise group_manage.ManageError(msg)

    async def _unsupported(self, *_args: object, **_kwargs: object) -> NoReturn:
        raise group_manage.ManageError("私聊群管仅开放已确认的绑定群改名。")

    member = mute = apply = _unsupported
