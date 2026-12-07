"""Opt-in buffer for one already-authorized Telegram private album; no I/O.

Callers supply the native media_group_id and authenticated bot identity for each
part; this helper neither establishes permission nor registers a listener.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from .identity import Platform

if TYPE_CHECKING:
    from collections.abc import Callable

    from .message import Attachment, IncomingMessage

_MAX_PARTS = 10
ALBUM_WINDOW_SECONDS = 2
_MAX_ID = (1 << 52) - 1
_MAX_GROUP_ID_LENGTH = 128
_MAX_CAPTION = 1024
_MAX_FILE_ID = 1024
_MAX_METADATA = 255


@dataclass(frozen=True, slots=True)
class AlbumKey:
    """One native group in one private chat of one Telegram bot (IDs, not tokens)."""

    bot_id: int
    chat_id: int
    media_group_id: str

    def __post_init__(self) -> None:
        if not all(
            type(i) is int and 0 < i <= _MAX_ID for i in (self.bot_id, self.chat_id)
        ):
            msg = "Expected positive numeric Telegram bot and private chat IDs"
            raise ValueError(msg)
        group = self.media_group_id
        if not (
            isinstance(group, str)
            and 0 < len(group) <= _MAX_GROUP_ID_LENGTH
            and group.isascii()
            and group.isprintable()
            and not any(c.isspace() for c in group)
        ):
            msg = "Expected a bounded native media group ID"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True, repr=False)
class AlbumPart:
    message_id: int
    caption: str
    attachment: Attachment


def _project_part(message: IncomingMessage) -> AlbumPart | None:
    ident = message.message_id
    if not (
        0 < len(ident) <= len(str(_MAX_ID)) and ident.isascii() and ident.isdecimal()
    ):
        return None
    number = int(ident)
    if not 0 < number <= _MAX_ID or str(number) != ident:
        return None
    if len(message.attachments) != 1 or len(message.text) > _MAX_CAPTION:
        return None
    attachment = message.attachments[0]
    if attachment.kind.value not in {"photo", "video", "document", "audio"}:
        return None
    if len(attachment.file_id) > _MAX_FILE_ID or any(
        field is not None and (not isinstance(field, str) or len(field) > _MAX_METADATA)
        for field in (attachment.file_name, attachment.mime_type)
    ):
        return None
    return AlbumPart(number, message.text, attachment)


class PrivateAlbumBuffer:
    """Single-use, single-key buffer; never extends its window or dispatches.

    First accepted copy wins, including on conflicting duplicate IDs. Extra or
    late parts are rejected. Call take_ready explicitly at/after the deadline;
    its result may be incomplete because Telegram does not send a part count.
    """

    def __init__(
        self, key: AlbumKey, *, clock: Callable[[], float] = monotonic
    ) -> None:
        self._key = key
        self._clock = clock
        self._deadline = clock() + ALBUM_WINDOW_SECONDS
        self._parts: dict[int, AlbumPart] = {}
        self._closed = False

    def add(self, key: AlbumKey, message: IncomingMessage) -> bool:
        """Accept only an already-authorized projection from this exact source."""
        if (
            self._closed
            or self._clock() >= self._deadline
            or key != self._key
            or message.platform is not Platform.TELEGRAM
            or message.scope != "private"
            or message.sender != message.chat
            or message.chat.platform_id != str(key.chat_id)
            or len(self._parts) >= _MAX_PARTS
        ):
            return False
        part = _project_part(message)
        if part is None or part.message_id in self._parts:
            return False
        self._parts[part.message_id] = part
        return True

    def take_ready(self) -> tuple[AlbumPart, ...] | None:
        """Consume once after the fixed window; None means early or already consumed."""
        if self._closed or self._clock() < self._deadline:
            return None
        self._closed = True
        parts = tuple(self._parts[i] for i in sorted(self._parts))
        self._parts.clear()
        return parts
