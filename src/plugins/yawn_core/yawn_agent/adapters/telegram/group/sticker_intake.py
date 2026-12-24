# ruff: noqa: TID252
"""Bind QQ's sticker intake to one explicit Telegram admin request and room."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)
from src.plugins.yawn_core.yawn_agent.private.sticker_tool import PROPERTIES
from src.plugins.yawn_core.yawn_agent.stickers import (
    library as sticker_library,
)
from src.plugins.yawn_core.yawn_agent.stickers import (
    policy as sticker_policy,
)
from src.plugins.yawn_core.yawn_agent.stickers.intake import (
    check_image_shape,
    intake_image,
)
from src.plugins.yawn_core.yawn_agent.stickers.labeler import vision_ready
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_PERMISSION,
    ERROR_UPSTREAM,
    ToolError,
)
from src.plugins.yawn_core.yawn_agent.tools.execution import (
    NativeToolBinding,
    ToolHandlerResult,
)
from src.yawn_telegram_media_update import GROUP_STICKER_COLLECTION_REQUEST

from ..private.attachment_export import _original
from ..private.sticker_choices import sticker_fields
from ..private.sticker_intake import _expected_media, _identify, _Labels
from ..private.sticker_send import sticker_media_for_telegram
from .member import current_group_member
from .stickers import STICKERS, _root

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import Attachment, IncomingMessage
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext


VISION = "TELEGRAM_GROUP_AGENT_STICKER_VISION"
_REVIEW = re.compile(r"审核通过我的表情[：: ]+([a-f0-9]{16})")


def _review_code(item: sticker_library.Sticker) -> str:
    # A rename or a metadata correction invalidates the old approval.
    stamp = (item.sticker_id, item.sha256, item.name, item.tags, item.description)
    return hashlib.sha256(repr(stamp).encode()).hexdigest()[:16]


def _source(event: GroupMessageEvent, incoming: IncomingMessage) -> Attachment | None:
    source_event = event.reply_to_message or event
    if (
        not isinstance(source_event, GroupMessageEvent)
        or not _original(source_event)
        or getattr(source_event, "edit_date", None) is not None
        or source_event.media_group_id is not None
        or not 0 < source_event.message_id <= event.message_id
        or (source := incoming_with_attachments_from_telegram(source_event)) is None
        or source.forwarded
        or (source.sender, source.chat) != (incoming.sender, incoming.chat)
        or len(source.attachments) != 1
    ):
        return None
    (attachment,) = source.attachments
    # TG sticker packs stay separate: this path ingests only photos/GIF.
    return (
        attachment
        if attachment.sticker_format is None and _expected_media(attachment)
        else None
    )


async def group_sticker_intake_binding(  # noqa: C901, PLR0913, PLR0915 - scoped port
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    *,
    group_id: int,
    owner_id: int,
    request: str,
    allowed: Callable[[], Awaitable[bool]],
    require_context: Callable[[ToolExecutionContext], None],
) -> NativeToolBinding | None:
    from ..private.auto_sticker import _scope_state
    from .stickers import _state_path

    steal = request.startswith("同意收藏表情")
    vision = request.startswith("识图并收藏表情")
    review = _REVIEW.fullmatch(request)
    if (
        not isinstance(event, GroupMessageEvent)
        or not _original(event)
        or getattr(event, "edit_date", None) is not None
        or event.from_.is_bot
    ):
        return None
    attachment = None
    if review:
        fields: dict[str, Any] = {"id": review[1]}
    else:
        literal = request.removeprefix("同意") if steal else request
        match = GROUP_STICKER_COLLECTION_REQUEST.fullmatch(
            literal.removeprefix("识图并").strip() if vision else literal.strip()
        )
        if not match or (attachment := _source(event, incoming)) is None:
            return None
        if not (labels := sticker_fields(match[1])):
            return None
        fields = labels
    room, actor = event.chat.id, event.from_.id
    root = _root(int(bot.self_id), room)
    collector = sticker_library.group_collection_owner(root, group_id, owner_id)
    path = _state_path(root)
    if path is None:
        return None
    state, lock = _scope_state(path)
    quota = sticker_policy.steal_key(group_id)
    used = False

    async def authorized() -> bool:
        if os.getenv(STICKERS) != "1" or not await allowed():
            return False
        settings = sticker_policy.effective_settings(group_id)
        if (
            not settings.enabled
            or not settings.group_open(group_id)
            or settings.collect_mode == "off"
            or _state_path(root) != path
            or (
                steal
                and (
                    settings.steal_mode != "auto"
                    or not settings.steal_open(group_id)
                    or not settings.steal_photos
                    or state.steals_today(quota) >= settings.group_daily_steals
                    or state.sender_steals_today(owner_id)
                    >= settings.steal_sender_daily
                    or state.steal_cooldown(quota, settings.steal_cooldown_seconds)
                )
            )
            or owner_id in settings.steal_protected_users
            or sticker_library.scoped_collection_protected(root, collector=collector)
            or (
                vision
                and (
                    os.getenv(VISION) != "1"
                    or not settings.ai_label_enabled
                    or not vision_ready()
                )
            )
            or (
                attachment is not None
                and (
                    attachment.size_bytes is None
                    or not 0 < attachment.size_bytes <= settings.max_bytes
                )
            )
        ):
            return False
        try:
            member = await current_group_member(bot, room, actor)
        except (TelegramAdapterException, TimeoutError):
            return False
        return (
            member is not None
            and member.status in {"creator", "administrator"}
            and not member.user.is_bot
            and await allowed()
            and os.getenv(STICKERS) == "1"
            and (not vision or os.getenv(VISION) == "1")
        )

    async def available() -> bool:
        return (
            not used
            and await authorized()
            and await asyncio.to_thread(
                sticker_library.scoped_sticker_intake_ready, root
            )
        )

    async def execute(
        args: dict[str, Any], context: ToolExecutionContext
    ) -> ToolHandlerResult:
        nonlocal used
        require_context(context)
        if args != fields or not await available() or used:
            raise ToolError("本轮未授权收藏此表情。", code=ERROR_PERMISSION)
        used = True
        async with lock:
            return await store()

    async def approve(code: str) -> ToolHandlerResult:
        try:
            scope = (group_id, owner_id)
            member = sticker_library.ScopedStickerOwner.read(
                root, group_owner=scope
            )
            selected = [
                item
                for item in member.collected
                if item.status == sticker_library.STATUS_PENDING
                and _review_code(item) == code
            ]
            if (
                len(selected) == 1
                and await authorized()
                and sticker_library.approve_scoped_pending_sticker(
                    root, selected[0], group_owner=scope
                )
            ):
                return ToolHandlerResult(
                    {"approved": True, "name": selected[0].name}
                )
        except (sticker_library.StickerError, OSError):
            pass
        raise ToolError("这项待审表情不属于本人或已变化。", code=ERROR_PERMISSION)

    async def store() -> ToolHandlerResult:  # noqa: C901 - recheck on each await
        if not await authorized():
            raise ToolError("本群收藏权限已失效。", code=ERROR_PERMISSION)
        if review:
            return await approve(review[1])
        if attachment is None:
            raise ToolError("需回复本人原图。", code=ERROR_PERMISSION)
        try:
            data = await TelegramFileDownload(bot).download(
                attachment.file_id,
                file_name=attachment.file_name or "sticker",
                size_bytes=attachment.size_bytes,
            )
        except (TelegramFileDownloadError, MediaSizeLimitError):
            raise ToolError(
                "暂时无法读取这张图片，未收藏。", code=ERROR_UPSTREAM
            ) from None
        current = sticker_policy.effective_settings(group_id)
        media = sticker_media_for_telegram(data)
        if (
            len(data) > current.max_bytes
            or media is None
            or media.kind is not _expected_media(attachment)
        ):
            msg = "仅支持上限内的 PNG、JPEG 或 GIF 动图。"
            raise ToolError(msg, code=ERROR_UPSTREAM)
        if not await authorized():
            raise ToolError("本群收藏权限已失效。", code=ERROR_PERMISSION)
        try:
            chosen = _Labels(
                name="" if vision and fields["name"] == "自动命名" else fields["name"],
                tags=tuple(fields.get("tags", ())),
                description=fields.get("description", ""),
            )
            if vision:
                check_image_shape(data, current)
                identified = await _identify(
                    data, root, chosen, current, authorized, collector=collector
                )
                if not isinstance(identified, _Labels) or not await authorized():
                    raise ToolError(
                        "识图未通过或授权有变，未入库。", code=ERROR_PERMISSION
                    )
                chosen = identified
            result = await intake_image(
                data,
                name=chosen.name,
                tags=chosen.tags,
                description=chosen.description,
                source="member",
                status=(
                    sticker_library.STATUS_PENDING
                    if vision
                    else sticker_library.STATUS_ACTIVE
                ),
                settings=current,
                use_ai=False,
                private_root=root,
                origin={"via": "telegram_group_collect", "collector": collector},
            )
        except (sticker_library.StickerError, OSError):
            raise ToolError(
                "这张表情不能写入本群表情库。", code=ERROR_UPSTREAM
            ) from None
        if result.created and steal:
            state.note_steal(quota, owner_id)
        if vision:
            if (
                not result.created
                or result.sticker.status != sticker_library.STATUS_PENDING
            ):
                raise ToolError("未创建待审表情。", code=ERROR_UPSTREAM)
            return ToolHandlerResult(
                {
                    "created": True,
                    "pending": True,
                    "name": result.sticker.name,
                    "tags": list(result.sticker.tags),
                    "description": result.sticker.description,
                    "review": f"审核通过我的表情 {_review_code(result.sticker)}",
                }
            )
        return ToolHandlerResult(
            {
                "created": result.created,
                "name": result.sticker.name,
                "reaction_id": result.sticker.sticker_id,
            }
        )

    if not await available():
        return None
    return NativeToolBinding(
        available=available,
        execute=execute,
        platform_description=(
            "仅审核本人原话指定的待审表情。"
            if review
            else "只收藏本人指定的照片或动图，所有字段原样使用，待审时返回审核指令。"
        ),
        fields=frozenset(fields),
        property_overrides={
            key: {
                **({"type": "string"} if key == "id" else PROPERTIES[key]),
                "enum": [value],
            }
            for key, value in fields.items()
        },
        options={} if review else {"name": (fields["name"],)},
    )
