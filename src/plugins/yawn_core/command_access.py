"""命令权限与帮助可见性的共享上下文。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .command_identity import command_storage_ids, require_command_actor
from .game_registry import GameKind, resolve_game_access
from .permission import get_user_feature_status
from .platform.command import ChatScope
from .platform.identity import Platform
from .superuser import full_access_enabled, superuser_full_access
from .superuser import is_superuser as check_superuser

if TYPE_CHECKING:
    from nonebot.adapters import Event
    from nonebot_plugin_orm import async_scoped_session

    from .command_catalog import CommandPermission, CommandScope
    from .platform.command import CommandActor


@dataclass(frozen=True, slots=True)
class CommandAccessContext:
    """一次命令请求中可复用的作用域、功能、身份和玩法快照。"""

    user_id: int
    group_id: int | None
    enabled_features: frozenset[str] = frozenset()
    is_superuser: bool = False
    is_group_admin: bool = False
    is_room_host: bool = False
    is_player: bool = False
    current_game: GameKind | None = None
    platform: Platform = Platform.QQ

    @property
    def chat_scope(self) -> ChatScope:
        return "group" if self.group_id is not None else "private"

    @property
    def can_manage_room(self) -> bool:
        return self.is_room_host or self.is_group_admin or self.is_superuser

    def feature_enabled(self, feature: str | None) -> bool:
        return feature is None or feature in self.enabled_features

    def allows(
        self,
        *,
        scope: CommandScope,
        feature: str | None,
        permission: CommandPermission,
    ) -> bool:
        """只解析通用可见性；业务 handler 仍需执行最终鉴权。"""

        if scope == "group" and self.group_id is None:
            return False
        if scope == "private" and self.group_id is not None:
            return False
        if not self.feature_enabled(feature):
            return False
        permission_allowed = {
            "everyone": True,
            "superuser": self.is_superuser,
            "group_admin": self.is_group_admin
            or (self.is_superuser and full_access_enabled()),
            "room_host_or_admin": self.can_manage_room,
            "player": self.is_player,
        }
        return permission_allowed[permission]


async def resolve_command_access_context(
    event: Event,
    session: async_scoped_session,
) -> CommandAccessContext:
    """从真实事件、功能设置和玩法登记生成统一访问上下文。"""

    return await command_access_for_actor(require_command_actor(event), session)


async def command_access_for_actor(
    actor: CommandActor, session: async_scoped_session
) -> CommandAccessContext:
    """调用者负责认证平台角色；此处只解析内部身份、权限与功能。"""
    user_id, group_id = await command_storage_ids(actor, session)
    is_superuser = check_superuser(actor.sender.platform_id, actor.sender.platform)
    feature_status = await get_user_feature_status(user_id, group_id, session)
    game_access = (
        resolve_game_access(group_id, user_id)
        if actor.sender.platform is Platform.QQ
        else None
    )
    return CommandAccessContext(
        user_id=user_id,
        group_id=group_id,
        enabled_features=frozenset(
            key for key, _display, enabled, _source in feature_status if enabled
        ),
        is_superuser=is_superuser,
        # 超级管理员按群管对待（受 SUPERUSER_FULL_ACCESS 控制），与 handler 口径一致
        is_group_admin=actor.is_group_admin
        or superuser_full_access(actor.sender.platform_id, actor.sender.platform),
        is_room_host=bool(game_access and game_access.is_room_host),
        is_player=bool(game_access and game_access.is_player),
        current_game=game_access.kind if game_access else None,
        platform=actor.sender.platform,
    )


__all__ = ["ChatScope", "CommandAccessContext", "resolve_command_access_context"]
