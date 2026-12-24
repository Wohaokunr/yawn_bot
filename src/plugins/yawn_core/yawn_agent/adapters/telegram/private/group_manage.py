# ruff: noqa: TID252
"""Private requests over the original group-management policy and audit."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn

from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.yawn_agent.group import group_manage
from src.plugins.yawn_core.yawn_agent.tools.registry import allowlist_covers

from ..group.manage import _SWITCH, native_group_role
from ..group.notices import TOOL_FOR_ACTION, TelegramNotices

if TYPE_CHECKING:
    from src.plugins.yawn_core.yawn_agent.group.agent_bridge import RelayScope

    from .relay import _Relay


@dataclass(slots=True)
class PrivateGroupAction:
    relay: _Relay
    scope: RelayScope
    action: str = "rename"

    @property
    def supported_actions(self) -> frozenset[str]:
        return frozenset({"rename", "announce", "delete_notice"})

    async def access(self) -> group_manage.Access:
        if (
            os.getenv(_SWITCH) != "1" or not group_manage.enabled()
            or not isinstance(self.relay.event, PrivateMessageEvent)
            or self.action not in self.supported_actions
        ):
            raise group_manage.ManageError("本群未开放群管代办。")
        auth = await self.relay.access()
        if not auth or auth.scope != self.scope:
            raise group_manage.ManageError("当前群或私聊授权已变更。")
        bot = self.relay.bot
        room = int(self.scope.group.platform_id)
        user = await native_group_role(
            bot, room, int(self.scope.actor.platform_id), self.action
        )
        role = await native_group_role(bot, room, int(bot.self_id), self.action)
        if not user or not role:
            msg = "你和 Bot 都必须有本群对应的管理权限。"
            raise group_manage.ManageError(msg)
        access = group_manage.Access(
            self.scope.group_id,
            self.scope.user_id,
            user,
            role,
            group_manage.policy_for(self.scope.group_id, strict=True),
            native=self,
        )
        if self.action in TOOL_FOR_ACTION:
            from .relay import get_session

            async with get_session() as db:
                cfg = await db.get(GroupAgentConfig, self.scope.group_id)
                if cfg is None or not allowlist_covers(
                    TOOL_FOR_ACTION[self.action], set(cfg.tool_allowlist or ()),
                ):
                    msg = "本群未授权 Bot 执行这项公告操作。"
                    raise group_manage.ManageError(msg)
            # A private command ID and a group delivery ID are unrelated sequences.
            access.notices = TelegramNotices(
                bot, self.relay.adapter, room, self.scope.group_id, 0, self.allowed,
                private_issuer=self.scope.user_id,
            )
        if reason := group_manage.action_block_reason(access, self.action):
            raise group_manage.ManageError(reason)
        return access

    async def allowed(self) -> bool:
        try:
            await self.access()
        except group_manage.ManageError:
            return False
        return True

    @property
    def field(self) -> str:
        return {"announce": "content", "delete_notice": "notice_id"}.get(
            self.action, "name",
        )

    async def own_notices(self) -> str:
        # Require the same live publication grant as the original relay. Keep
        # actual notice bodies out of the private model, including on failure.
        access = await self.access()
        if access.notices is None:
            raise group_manage.ManageError("没有当前群的公告权限。")
        rows = await group_manage.list_notices(access)
        lines = [
            f"{row['publish_time']}  {row['notice_id']}  {row['content'][:36]}"
            for row in rows[:10]
        ]
        if not lines:
            return "未找到你通过此 Bot 私聊发到该群的公告回执。"
        return "你通过此 Bot 私聊发到该群的最近公告回执：\n" + "\n".join(lines)

    def raw(self, body: str) -> dict[str, str]:
        return {"notice_id" if self.action == "delete_notice" else "text": body}

    async def prepare(self, body: str) -> str:
        _, normalized = await group_manage.describe(
            await self.access(), self.action, self.raw(body), "绑定群"
        )
        return normalized[self.field]

    async def execute(self, body: str) -> str:
        access = await self.access()
        _, normalized = await group_manage.describe(
            access, self.action, self.raw(body), "绑定群"
        )
        if normalized[self.field] != body:
            raise group_manage.ManageError("预览内容已变更。")
        result = await group_manage.execute(
            access, self.action, normalized, source="telegram_private"
        )
        if self.action == "delete_notice":
            if not result["index_removed"]:
                return "Telegram 已删除该公告，回执记录暂未更新。"
            return "已撤回预览中的本人公告。"
        if self.action == "announce":
            if not result["indexed"]:
                return "公告已发布但回执未能保存，请勿重复发布。"
            return f"公告已发到预览中的群，回执：{result['notice_id']}。"
        return "已修改预览中的群名。"

    async def rename(self, title: str) -> None:
        await self.access()
        if not await self.relay.bot.set_chat_title(
            chat_id=int(self.scope.group.platform_id), title=title
        ):
            msg = "Telegram 没有确认群名已修改。"
            raise group_manage.ManageError(msg)

    async def _unsupported(self, *_args: object, **_kwargs: object) -> NoReturn:
        raise group_manage.ManageError("私聊群管仅开放已确认的绑定群改名和本人公告。")

    member = mute = apply = _unsupported
