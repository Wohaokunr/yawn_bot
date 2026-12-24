# ruff: noqa: TID252
"""Receiver-scoped QQ memory_link controls. No automatic group/private sharing."""

from __future__ import annotations

import os
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ...memory import link as memory_link
from ...private.tools import TOOLS_BY_NAME, ScopedPrivateLeaf
from ...tools.args import ERROR_PERMISSION, ToolError
from .bridge_memory import (
    _key,
    read_shared_note,
    revoke_for_owner,
    shareable_note,
)
from .private.pilot_bootstrap import _MEMORY_ROOT, _configured_private_root
from .private.profile import (
    TelegramPrivateRecord,
    _record_directory,
    _record_filename,
    _update_scoped_record,
    read_telegram_private_record,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ...group.agent_bridge import RelayScope
    from ...private.tools import PrivateToolContext

_COMMANDS = {
    "查看我的记忆互通设置": {"action": "view"},
    "私聊不再提绑定群": {"action": "mute_group", "group": "绑定群"},
    "私聊恢复提绑定群": {"action": "unmute_group", "group": "绑定群"},
    "关闭私聊群摘要": {"action": "group_talk", "on": False},
    "开启私聊群摘要": {"action": "group_talk", "on": True},
    "撤销绑定群共享记忆": {"action": "unshare"},
}
_KIND = TelegramPrivateRecord.MEMORY_LINK


def requested_link(text: str) -> tuple[dict[str, Any], str] | None:
    from .private.personal import _FACT_TYPES

    if command := _COMMANDS.get(text.strip()):
        return dict(command), ""
    match = re.fullmatch(r"向绑定群共享我的([^:：]+)[：:]\s*(.{1,100})", text.strip())
    if not match or not (key := _FACT_TYPES.get(match[1])):
        return None
    note = f"我的{match[1]}：{match[2]}"
    if not shareable_note(note):
        return None
    return {"action": "share", "keys": [key]}, note


def _read(scope: RelayScope) -> memory_link.LinkState | None:
    root = _configured_private_root(os.environ, _MEMORY_ROOT)
    if root is None:
        return None
    key = _key(scope)
    record = read_telegram_private_record(root, key, _KIND)
    if record is None:
        try:
            directory = _record_directory(root, key, _KIND, create=False)
            if directory is not None:
                (directory / _record_filename(key)).lstat()
        except FileNotFoundError:
            return memory_link.LinkState()
        except (OSError, RuntimeError, ValueError):
            return None
        # Never silently discard a malformed privacy decision.
        return None
    if not isinstance(record.get(memory_link.KEY), dict):
        return None
    return memory_link.state_from_record(record)


def permits_group_digest(scope: RelayScope) -> bool:
    """The owner's setting can reduce, never extend, the current relay grant."""
    state = _read(scope)
    return state is not None and state.group_visible_in_private(abs(scope.group_id))


def memory_link_leaf(  # noqa: C901 - one explicit owner port
    scope: RelayScope,
    request: tuple[dict[str, Any], str],
    *,
    allowed: Callable[[], Awaitable[bool]],
    preview: Callable[[str], Awaitable[bool]],
) -> ScopedPrivateLeaf | None:
    args, note = request
    root = _configured_private_root(os.environ, _MEMORY_ROOT)
    if root is None or not memory_link.enabled():
        return None
    action = args["action"]
    tool = TOOLS_BY_NAME["memory_link"]
    properties = {
        k: {**tool.properties[k], "enum": [value]} for k, value in args.items()
    }
    view = replace(
        tool,
        properties=properties,
        required=tuple(args),
        writes=action != "view",
        description="只处理本人明确指定的绑定群互通。共享仅预览原句，本人引用确认后才生效，不分享其他资料。",
    )
    used = False

    async def run(supplied: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:
        nonlocal used
        denied = ToolError("没有授权修改其他记忆或绑定群。", code=ERROR_PERMISSION)
        if (
            used
            or supplied != args
            or ctx.bot_id != int(scope.bot_id)
            or ctx.user_id != scope.user_id
            or not memory_link.enabled()
            or not await allowed()
            or root != _configured_private_root(os.environ, _MEMORY_ROOT)
        ):
            raise denied
        used = True
        if action == "share":
            proposed = await preview(note)
            return {"proposed": proposed, "needs_confirm": proposed, "shared": False}
        if action == "unshare":
            if read_shared_note(scope) is None:
                return {"revoked": False}
            return {"revoked": revoke_for_owner(int(scope.bot_id), _key(scope).actor)}
        # Mapped TG group keys are negative. QQ's preference codec accepts only
        # positive keys; this projection lives exclusively under this TG actor.
        group = abs(scope.group_id)
        if action != "view":

            def update(record: dict[str, Any]) -> tuple[dict[str, Any], None]:
                if action == "group_talk":
                    memory_link.set_groups_in_private(
                        ctx.user_id,
                        on=args["on"],
                        now=ctx.now,
                        record=record,
                    )
                else:
                    memory_link.set_muted(
                        ctx.user_id,
                        group,
                        muted=action == "mute_group",
                        now=ctx.now,
                        group_name="绑定群",
                        record=record,
                    )
                return record, None

            try:
                _update_scoped_record(root, _key(scope), _KIND, {}, update)
            except (OSError, RuntimeError, ValueError) as exc:
                raise denied from exc
        state = _read(scope)
        if state is None or not await allowed():
            raise denied
        return {
            "groups_in_private": state.groups_in_private,
            "muted": group in state.muted_groups,
            "has_shared_note": read_shared_note(scope) is not None,
            "visible": state.group_visible_in_private(group),
        }

    return ScopedPrivateLeaf(view, run)
