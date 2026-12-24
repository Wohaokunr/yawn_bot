# ruff: noqa: TID252
"""Send a single same-room reply through the shared delivery path."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.yawn_agent.speech.delivery import deliver_parts
from src.plugins.yawn_core.yawn_agent.speech.receipt import (
    DELIVERY_CONFIRMED_SUCCESS,
    DELIVERY_UNKNOWN,
    MAX_OUTBOUND_SEGMENTS,
    MAX_OUTBOUND_TEXT_CHARS,
    SendResult,
)
from src.plugins.yawn_core.yawn_agent.speech.rhythm import (
    parse_rhythm_markup,
    plan_text_rhythm,
)
from src.plugins.yawn_core.yawn_agent.speech.text import prepare_text
from src.plugins.yawn_core.yawn_agent.stickers.markup import has_sticker_markup
from src.plugins.yawn_core.yawn_agent.tools.args import ToolError
from src.plugins.yawn_core.yawn_agent.tools.execution import (
    NativeToolBinding,
    ToolHandlerResult,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext


_REQUEST = re.compile(
    r"(?:请)?(?:在)?本群(整段|分条|连发|蹦字)?(回答|回复)[：:]\s*(.+)", re.DOTALL
)
_RHYTHMS = {"整段": "block", "分条": "split", "连发": "burst", "蹦字": "pop"}


_NATIVE = {
    "原图": ("photo", "image"),
    "原动图": ("animation", "image"),
    "原视频": ("video", "video"),
    "原语音": ("voice", "record"),
}
_SUFFIX = re.compile(
    r"\[(原图|原动图|原语音|原视频|骰子|表情[:：][^\[\]\r\n]{1,24})\]$"
)
_MEDIA_FLAG = "TELEGRAM_GROUP_AGENT_MEDIA_REPLY"


@dataclass(frozen=True)
class _Tail:
    segment: dict[str, Any]
    available: Callable[[], Awaitable[bool]]
    send: Callable[[ToolExecutionContext], Awaitable[int | None]]


def _reference(event: GroupMessageEvent, kind: str) -> tuple[str, str] | None:
    """Only one original from the requesting member, in the current room."""
    from src.plugins.yawn_core.platform.telegram import native_message_from_telegram

    from ..private.attachment_export import _original

    quote = event.reply_to_message
    if (
        not isinstance(quote, GroupMessageEvent)
        or quote.from_.is_bot
        or quote.from_.id != event.from_.id
        or quote.chat.id != event.chat.id
        or not _original(quote)
        or not 0 < quote.message_id < event.message_id
        or quote.media_group_id is not None
        or getattr(quote, "edit_date", None)
        or (native := native_message_from_telegram(quote)) is None
    ):
        return None
    media = getattr(native, kind, None)
    if kind == "photo":
        media = media[-1] if isinstance(media, list) and media else None
    if media is None or not all(
        isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,512}", value)
        for value in (media.file_id, media.file_unique_id)
    ):
        return None
    return media.file_id, media.file_unique_id


@dataclass
class NativeGroupReply:
    group_id: int
    user_id: int
    message_id: int
    request: str
    allowed: Callable[[], Awaitable[bool]]
    deliver: Callable[[str, int | None], Awaitable[int | None]]
    attempted: bool = False
    reserved: bool = False
    mention: int | None = None
    tail: _Tail | None = None

    async def bind_native(
        self,
        bot: Bot,
        event: GroupMessageEvent,
    ) -> NativeToolBinding | None:
        from src.yawn_telegram_adapter import Adapter

        match = _REQUEST.fullmatch(self.request)
        if match is None:
            return None
        self.reserved = True
        literal = match[3].strip()
        self.mention = event.from_.id if literal.startswith("[提及我]") else None
        if token := _SUFFIX.search(literal):
            if not isinstance(bot.adapter, Adapter) or event.from_.is_bot:
                return None
            self.tail = await self._tail(bot, event, token[1])
            if self.tail is None or not await self.tail.available():
                return None
            literal = literal[: token.start()].strip()
        literal = literal.removeprefix("[提及我]").strip()
        if not literal or _SUFFIX.search(literal) or "[提及我]" in literal:
            return None
        self.request = self.request[: match.start(3)] + literal
        return self.binding()

    async def _tail(
        self,
        bot: Bot,
        event: GroupMessageEvent,
        marker: str,
    ) -> _Tail | None:
        if marker.startswith("表情"):
            return await self._reaction(bot, event, marker[3:])
        from src.yawn_telegram_adapter import Adapter

        adapter = bot.adapter
        if not isinstance(adapter, Adapter):
            return None
        if marker == "骰子":
            kind = "dice"
            refs = ("🎲", "🎲")
            segment = {"type": "dice"}
        else:
            kind, segment_type = _NATIVE[marker]
            selected = _reference(event, kind)
            if not selected or os.getenv(_MEDIA_FLAG) != "1":
                return None
            refs = selected
            segment = {"type": segment_type, "file": "reply:original"}

        async def ready() -> bool:
            return await self.allowed() and (
                kind == "dice"
                or (os.getenv(_MEDIA_FLAG) == "1" and refs == _reference(event, kind))
            )

        async def send(_context: ToolExecutionContext) -> int | None:
            return await adapter.send_group_reply_tail(
                bot,
                chat_id=event.chat.id,
                kind=kind,
                value=refs[0],
                unique=refs[1],
                before_attempt=ready,
            )

        return _Tail(segment, ready, send)

    async def _reaction(
        self,
        bot: Bot,
        event: GroupMessageEvent,
        name: str,
    ) -> _Tail | None:
        from .stickers import group_sticker_bindings

        def require(context: ToolExecutionContext) -> None:
            if (
                context.actor_user_id != self.user_id
                or context.group_id != self.group_id
            ):
                raise PermissionError

        bindings = await group_sticker_bindings(
            bot=bot,
            room=event.chat.id,
            actor=event.from_.id,
            group=self.group_id,
            request="发表情 " + name,
            allowed=self.allowed,
            require_context=require,
        )
        port = bindings.get("send_message")
        if port is None:
            return None
        fields = port.property_overrides["segments"]["items"]["properties"]
        segment = {"type": "reaction", "reaction_id": fields["reaction_id"]["enum"][0]}

        async def send(context: ToolExecutionContext) -> int | None:
            receipt = await port.execute({"segments": [segment]}, context)
            return receipt.result.get("message_id")

        return _Tail(segment, port.available, send)

    def binding(self) -> NativeToolBinding | None:
        match = _REQUEST.fullmatch(self.request)
        if match is None or not match[3].strip() or self.message_id <= 0:
            return None

        async def available() -> bool:
            return (
                not self.attempted
                and await self.allowed()
                and (not self.tail or await self.tail.available())
            )

        kinds = ["text", "reply"]
        extra: dict[str, Any] = {}
        if self.mention:
            kinds.append("at")
            extra["user_id"] = {"type": "integer", "enum": [self.mention]}
        if self.tail:
            kinds.append(self.tail.segment["type"])
            extra.update(
                {
                    key: {"type": "string", "enum": [value]}
                    for key, value in self.tail.segment.items()
                    if key != "type"
                }
            )

        return NativeToolBinding(
            available,
            self.execute,
            actions=frozenset({"send_group_msg"}),
            fields=frozenset({"segments", "rhythm"}),
            options={"rhythm": (_RHYTHMS.get(match[1], "auto"),)} if match[1] else {},
            platform_description=(
                "只在本群回复当前本人。回复指原样复述，回答指对问题生成答案。"
                "首段可用 reply 引用本条；"
                + ("[提及我] 对应用 at 提及本人；" if self.mention else "")
                + "正文仅含 text，多段或 ||| 按指定节奏分条，标记不写进正文。"
                + (
                    f"最后追加指定的 {self.tail.segment['type']} 段。"
                    if self.tail
                    else ""
                )
                + "只调用一次。"
            ),
            property_overrides={
                "segments": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_OUTBOUND_SEGMENTS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "enum": kinds},
                            **extra,
                            "message_id": {
                                "type": "integer",
                                "enum": [self.message_id],
                            },
                            "text": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": MAX_OUTBOUND_TEXT_CHARS,
                            },
                        },
                        "required": ["type"],
                        "additionalProperties": False,
                    },
                }
            },
        )

    async def _segments(
        self, args: dict[str, Any], denied: PermissionError
    ) -> tuple[list[dict[str, Any]], bool]:
        segments = list(args["segments"])
        reply = bool(
            segments and segments[0] == {"type": "reply", "message_id": self.message_id}
        )
        if reply:
            segments.pop(0)
        if self.mention and (
            not segments or segments.pop(0) != {"type": "at", "user_id": self.mention}
        ):
            raise denied
        if self.tail and (
            not segments
            or segments.pop() != self.tail.segment
            or not await self.tail.available()
        ):
            raise denied
        if not segments or any(
            set(part) != {"type", "text"}
            or part["type"] != "text"
            or not part["text"].strip()
            for part in segments
        ):
            raise denied
        return segments, reply

    async def execute(  # noqa: C901 - one paced send and its verified tail
        self,
        args: dict[str, Any],
        context: ToolExecutionContext,
    ) -> ToolHandlerResult:
        denied = PermissionError(
            "仅允许按本条原文在当前群回复，不能代发到其他消息或群。"
        )
        match = _REQUEST.fullmatch(self.request)
        if (
            match is None
            or self.attempted
            or context.actor_user_id != self.user_id
            or context.group_id != self.group_id
            or not await self.allowed()
        ):
            raise denied
        segments, reply = await self._segments(args, denied)
        text = "|||".join(segment["text"] for segment in segments)
        if (
            len(text) > MAX_OUTBOUND_TEXT_CHARS
            or has_sticker_markup(text)
            or (match[2] == "回复" and text != match[3].strip())
        ):
            raise denied
        markup = parse_rhythm_markup(text)
        rhythm = plan_text_rhythm(
            markup.text,
            parts=markup.parts,
            declared=_RHYTHMS.get(match[1]) or str(args.get("rhythm") or markup.rhythm),
            scene="tool_result",
        )
        prepared = tuple(
            prepare_text(part, speech_scene="tool_result", speech_autofix=False)[0]
            for part in rhythm.parts
        )
        if not prepared:
            raise denied
        receipts: set[int] = set()

        async def send_one(part: str, index: int) -> SendResult:
            try:
                if not await self.allowed():
                    return SendResult(
                        sent=False,
                        message_id=None,
                        normalized_text=part,
                        segment_types=("text",),
                        delivery_state=DELIVERY_UNKNOWN,
                    )
                receipt = await self.deliver(
                    ("你 " if self.mention and index == 0 else "")
                    + part,
                    self.message_id if index == 0 and reply else None,
                )
            except (
                TelegramOutboundAuthorizationError,
                TelegramAdapterException,
                TimeoutError,
            ):
                receipt = None
            confirmed = receipt is not None and receipt not in receipts
            if receipt is not None:
                receipts.add(receipt)
            return SendResult(
                sent=confirmed,
                message_id=receipt if confirmed else None,
                normalized_text=part,
                segment_types=("text",),
                delivery_state=DELIVERY_CONFIRMED_SUCCESS
                if confirmed
                else DELIVERY_UNKNOWN,
            )

        # Do not retry a partial or ambiguous send. Confirmation is not equivalent
        # to ending a tool turn: an uncertain receipt also closes the turn.
        self.attempted = True
        outcome = await deliver_parts(
            prepared,
            send_one=send_one,
            merge="\n".join,
            delays=rhythm.delays,
            group_id=self.group_id,
        )
        confirmed = not outcome.stopped and all(item.sent for item in outcome.results)
        ids = [r.message_id for r in outcome.delivered]
        if self.tail and confirmed:
            try:
                extra = (
                    await self.tail.send(context)
                    if await self.tail.available()
                    else None
                )
            except (
                ToolError,
                TelegramAdapterException,
                TelegramOutboundAuthorizationError,
                TimeoutError,
                PermissionError,
            ):
                extra = None
            confirmed = type(extra) is int and extra > 0 and extra not in receipts
            if confirmed:
                ids.append(extra)
        return ToolHandlerResult(
            {
                "message_ids": ids,
                "planned": outcome.planned + int(self.tail is not None),
                "confirmed": confirmed,
                "ok": confirmed,
                "status": "confirmed" if confirmed else "unconfirmed",
            },
            ends_turn=True,
            delivery_confirmed=confirmed,
        )
