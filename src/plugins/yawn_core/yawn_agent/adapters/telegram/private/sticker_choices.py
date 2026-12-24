"""Explicit owner-selected references, using the original ten-minute sticker window."""

from __future__ import annotations

import re
from time import monotonic
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.yawn_agent.memory.hygiene import contains_pii, reject_reason
from src.plugins.yawn_core.yawn_agent.private.sticker_tool import (
    PROPERTIES,
    RECENT_PER_USER,
    RECENT_SECONDS,
    RecentStickerImages,
    pick_sticker_image,
)
from src.plugins.yawn_core.yawn_agent.stickers.library import (
    clean_description,
    clean_name,
    clean_tags,
    scoped_collection_protected,
)
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ToolError,
    validate_tool_arguments,
)

from .attachment_export import _original, _quoted_attachment
from .sticker_send import telegram_private_sticker_root

if TYPE_CHECKING:
    from src.plugins.yawn_core.platform.identity import ChatIdentity
    from src.plugins.yawn_core.platform.message import Attachment, IncomingMessage

    from .history import TelegramTextHistoryKey

_STAGE = "/收藏表情 暂存候选"
_LIST = "/收藏表情 查看候选"
_CLEAR = "/收藏表情 清空候选"
CHOICE_COMMANDS = frozenset({_STAGE, _LIST, _CLEAR})
_AI = "识图并"
_REQUEST = re.compile(
    r"(?P<ai>识图并)?收藏我(?:(?P<recent>最近)的|的(?:第(?P<index>[1-4])张)?)表情"
    r"(?:[：:]\s*(?P<fields>[^|\r\n]*(?:\|[^|\r\n]*){0,2}))?"
)


def safe_fields(name: str, tags: list[str], description: str) -> bool:
    return (
        clean_name(name) == name
        and clean_tags(tags) == tuple(tags)
        and clean_description(description) == description
        and all(
            value.isprintable() and not contains_pii(value) and not reject_reason(value)
            for value in (name, *tags, description)
            if value
        )
    )


def explicit_vision(text: str) -> bool:
    return text.strip().startswith(_AI)


def private_sticker_request(text: str) -> dict[str, Any] | None:
    """Only the author supplies the index, the labels and any vision consent."""
    from .sticker_tool_send import sticker_owner_request

    match = _REQUEST.fullmatch(text.strip())
    if not match:
        return sticker_owner_request(text)
    fields = sticker_fields(match["fields"] or "", require_name=not match["ai"])
    if fields is None:
        return None
    args = {"action": "steal", **fields}
    if match["index"] or match["recent"]:
        args["index"] = int(match["index"] or 1)
    return args


def sticker_fields(text: str, *, require_name: bool = True) -> dict[str, Any] | None:
    """QQ's common name, tag array and description limits for either chat type."""
    fields = [part.strip() for part in text.split("|")]
    if len(fields) > 3:  # noqa: PLR2004
        return None
    name, tags, description = [*fields, "", ""][:3]
    labels = [item for item in re.split(r"[,，、\s]+", tags) if item]
    if (not name and require_name) or not safe_fields(name, labels, description):
        return None
    args: dict[str, Any] = {}
    if name:
        args["name"] = name
    if labels:
        args["tags"] = labels
    if description:
        args["description"] = description
    try:
        return validate_tool_arguments("stickers", PROPERTIES, (), args)
    except ToolError:
        return None


class TelegramStickerChoices:
    """No history query, no persistent media, and no automatic intake."""

    def __init__(self) -> None:
        self._images: RecentStickerImages[TelegramTextHistoryKey] = (
            RecentStickerImages()
        )

    def clear_scope(
        self,
        bot_id: int,
        user: ChatIdentity,
        *,
        keep: TelegramTextHistoryKey | None = None,
    ) -> None:
        for key in tuple(self._images.rows):
            if key.bot_id == bot_id and key.actor.user == user and key != keep:
                self._images.rows.pop(key, None)

    def _pool(
        self, key: TelegramTextHistoryKey, event: PrivateMessageEvent
    ) -> list[dict[str, Any]]:
        # Telegram timestamps bound source age; monotonic time bounds process retention.
        rows = self._images.recent(key)
        return sorted(
            (
                row
                for row in rows
                if row["source"] < event.message_id
                and 0 <= event.date - row["date"] < RECENT_SECONDS
            ),
            key=lambda row: row["source"],
            reverse=True,
        )

    def pick(
        self, key: TelegramTextHistoryKey, event: PrivateMessageEvent, index: int
    ) -> Attachment | None:
        if event.reply_to_message is not None:
            return None  # A quote and a recent index would select different sources.
        try:
            return pick_sticker_image(self._pool(key, event), index)["attachment"]
        except ToolError:
            return None

    def command(  # noqa: PLR0911 - explicit, local-only author notices
        self,
        key: TelegramTextHistoryKey,
        event: PrivateMessageEvent,
        incoming: IncomingMessage,
    ) -> str | None:
        from .sticker_intake import _allowed_settings, _expected_media

        command = incoming.text.strip()
        if (
            command not in CHOICE_COMMANDS
            or not _original(event)
            or getattr(event, "edit_date", None) is not None
            or incoming.forwarded
            or event.message_id <= 0
            or incoming.chat != key.actor.user
            or incoming.sender != key.actor.user
        ):
            return None
        if command == _CLEAR:
            self._images.rows.pop(key, None)
            return "已清空本私聊的临时表情候选。"
        root = telegram_private_sticker_root(key)
        settings = _allowed_settings(key)
        if (
            root is None
            or settings is None
            or not settings.private_steal_enabled
            or settings.steal_mode == "off"
            or scoped_collection_protected(root)
        ):
            self._images.rows.pop(key, None)
            return "目前不能使用本私聊的表情候选。"
        if command == _STAGE:
            quote = event.reply_to_message
            attachment = _quoted_attachment(event, incoming, include_stickers=True)
            if (
                not isinstance(quote, PrivateMessageEvent)
                or getattr(quote, "edit_date", None) is not None
                or not 0 <= event.date - quote.date < RECENT_SECONDS
                or attachment is None
                or _expected_media(attachment) is None
                or (
                    attachment.kind != AttachmentKind.STICKER
                    and not settings.steal_photos
                )
                or (attachment.size_bytes or 0) > settings.max_bytes
            ):
                return "请直接回复本私聊最近十分钟内你自己发的、允许收藏的单张原图。"
            pool = self._pool(key, event)
            if len(pool) >= RECENT_PER_USER and quote.message_id < pool[-1]["source"]:
                return "已有四张更新的候选。可先清空候选再指定这张。"
            if all(row["source"] != quote.message_id for row in pool):
                self._images.remember(
                    key,
                    [
                        {
                            "type": "image",
                            "source": quote.message_id,
                            "date": quote.date,
                            "attachment": attachment,
                        }
                    ],
                    now=monotonic() - (event.date - quote.date),
                )
                self._images.rows[key].sort(key=lambda row: row[1]["source"])
        pool = self._pool(key, event)
        if not pool:
            return "没有候选。回复自己的图片发送 /收藏表情 暂存候选；不下载、不识图。"
        lines = [f"第{i}张：原消息 {item['source']}" for i, item in enumerate(pool, 1)]
        return "\n".join(
            [
                "仅暂存最近十分钟的本人原图引用，最多四张，最新在前。",
                *lines,
                "发送「收藏我的第1张表情：名字 | 标签1 标签2 | 说明」；"
                "如同意交给识图模型命名，发送「识图并收藏我的第1张表情」。"
                "均需审核。可发送 /收藏表情 清空候选。",
            ]
        )
