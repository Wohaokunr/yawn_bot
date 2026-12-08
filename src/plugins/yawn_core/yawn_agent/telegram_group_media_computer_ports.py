"""Telegram room bindings for QQ stickers and read-only virtual computer tools.

An operator-provisioned sticker index belongs to one bot/room. Computer outputs
belong to one bot, room *and* actor. Neither port consults QQ or private data.
"""

from __future__ import annotations

import hashlib
import os
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.platform.identity import Platform

from . import sandbox_policy
from .sandbox_client import SandboxClient, SandboxError
from .telegram_group_stickers import STICKERS, group_sticker_bindings
from .tool_args import ERROR_PERMISSION, ToolError
from .tool_execution import ToolHandlerResult
from .tool_handlers.sandbox import list_workspace_files, read_workspace_file

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .tool_execution import NativeToolBinding, ToolExecutionContext

SANDBOX = "TELEGRAM_GROUP_AGENT_SANDBOX"


def group_actor_workspace(  # noqa: PLR0913 - both native and canonical scope
    bot: int, room: int, actor: int, *, bot_key: int, room_key: int, actor_key: int
) -> str:
    """Stable runner-safe name, independent of QQ/group/private namespaces."""
    identity = (
        f"telegram/group/v1:{bot}:{room}:{actor}:{bot_key}:{room_key}:{actor_key}"
    )
    return "tggr" + hashlib.sha256(identity.encode("ascii")).hexdigest()[:40]


def _closed() -> ToolError:
    return ToolError("这个工具在当前 Telegram 群不可用", code=ERROR_PERMISSION)


async def media_computer_bindings(  # noqa: C901, PLR0913 - bind scoped ports once per admitted turn
    *,
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    group_id: int,
    user_id: int,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
    request_text: str | None = None,
) -> dict[str, NativeToolBinding]:
    if os.getenv(STICKERS) != "1" and os.getenv(SANDBOX) != "1":
        return {}
    native_bot = int(bot.self_id)
    room, actor = event.chat.id, event.from_.id
    if not (
        incoming.platform is Platform.TELEGRAM
        and incoming.scope == "group"
        and event.chat.type in {"group", "supergroup"}
        and native_bot > 0 > room
        and actor > 0
        and incoming.chat.platform_id == str(room)
        and incoming.sender.platform_id == str(actor)
        and all(key < 0 for key in (group_id, user_id, bot_id))
    ):
        return {}

    from .tool_execution import NativeToolBinding

    bindings: dict[str, NativeToolBinding] = {}

    def require_context(context: ToolExecutionContext) -> None:
        if (context.group_id, context.actor_user_id) != (group_id, user_id):
            raise _closed()

    if os.getenv(STICKERS) == "1":
        native_request = request_text if request_text is not None else incoming.text
        original = (
            not incoming.forwarded
            and incoming.text.rstrip().endswith(native_request.strip())
            and incoming.message_id == str(event.message_id)
            and not event.has_protected_content
        )
        bindings.update(
            await group_sticker_bindings(
                bot=bot,
                room=room,
                actor=actor,
                group=group_id,
                request=native_request if original else None,
                allowed=allowed,
                require_context=require_context,
            )
        )

    if os.getenv(SANDBOX) != "1":
        return bindings

    workspace = group_actor_workspace(
        native_bot, room, actor, bot_key=bot_id, room_key=group_id, actor_key=user_id
    )

    async def computer_grant() -> bool:
        if os.getenv(SANDBOX) != "1" or not await allowed():
            return False
        settings = sandbox_policy.load_settings()
        # No exact-room admin attestation in this port. Never fall back to QQ
        # or assume a Telegram actor is an administrator.
        return (
            settings.enabled
            and settings.group_open(group_id)
            and not settings.admin_only
        )

    async def scoped_client() -> SandboxClient | None:
        if not await computer_grant():
            return None
        client = SandboxClient()
        try:
            await sandbox_policy.require_offline_private_runner(client)
            # A missing workspace lists as empty. Only an operator-populated
            # workspace is useful here; never create one or enumerate others.
            contents = await client.list_files(workspace, limit=1)
        except (sandbox_policy.SandboxPolicyError, SandboxError):
            return None
        if (
            not isinstance(contents, dict)
            or not contents.get("items")
            or not await computer_grant()
        ):
            return None
        return client

    async def computer_open() -> bool:
        return await scoped_client() is not None

    def computer(name: str) -> NativeToolBinding:
        async def execute(
            args: dict[str, Any], context: ToolExecutionContext
        ) -> ToolHandlerResult:
            require_context(context)
            client = await scoped_client()
            if client is None:
                raise _closed()
            if name == "list_sandbox_files":
                result = await list_workspace_files(args, client, workspace)
            elif name == "read_sandbox_file":
                result = await read_workspace_file(args, client, workspace)
            else:
                result = {
                    "available": True,
                    "read_only": True,
                    "execution": False,
                    "network": False,
                    "workspace": "本机器人、本群、当前成员的独立产物",
                    "tools": ["list_sandbox_files", "read_sandbox_file"],
                }
            if not await computer_grant():
                raise _closed()
            return ToolHandlerResult(result)

        return NativeToolBinding(available=computer_open, execute=execute)

    if await computer_open():
        for name in ("list_sandbox_files", "read_sandbox_file", "sandbox_info"):
            bindings[name] = computer(name)
    return bindings


__all__ = ["group_actor_workspace", "media_computer_bindings"]
