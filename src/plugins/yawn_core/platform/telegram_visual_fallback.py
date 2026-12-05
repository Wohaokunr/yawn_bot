"""Plain-text fallback for explicitly unresolved Telegram private visual media."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .identity import Platform
from .message import AttachmentKind

if TYPE_CHECKING:
    from .message import IncomingMessage


# Intentionally accepts only common emoji symbol ranges and sequence joiners,
# not arbitrary printable strings that might contain markup or instructions.
_EMOJI_SYMBOL = r"[\u2600-\u27BF\U0001F000-\U0001FAFF]"
_EMOJI_RUN = re.compile(rf"{_EMOJI_SYMBOL}(?:{_EMOJI_SYMBOL}|[\u200D\uFE0F])*")
_MAX_EMOJI_LENGTH = 32


def _emoji(value: str | None) -> str:
    if (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_EMOJI_LENGTH
        and _EMOJI_RUN.fullmatch(value)
        and value.replace("\u200d", "").isprintable()
    ):
        return f" {value}"
    return ""


def telegram_private_visual_fallbacks(
    message: IncomingMessage, *, unresolved_positions: frozenset[int]
) -> tuple[str, ...]:
    """Build plain placeholder strings in original attachment order.

    Pass zero-based positions only when a visual format isn't supported or
    cannot be decoded. Keep download-limit errors on their separate path.
    This neither runs the decoder nor sends anything, and does not include
    captions, filenames, paths, or platform identifiers in the fallback.
    """
    if message.platform is not Platform.TELEGRAM or message.scope != "private":
        return ()
    indices = frozenset(i for i in unresolved_positions if type(i) is int)
    result = []
    for index, attachment in enumerate(message.attachments):
        if index not in indices:
            continue
        if attachment.kind is AttachmentKind.STICKER:
            result.append(f"[未能识别贴纸{_emoji(attachment.sticker_emoji)}]")
        elif attachment.kind is AttachmentKind.ANIMATION:
            result.append("[未能识别动图]")
    return tuple(result)
