# ruff: noqa: TID252, E501, PLR0913, PERF203
"""QQ 消息段合并、文件清理和分条发送。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from nonebot.adapters.onebot.v11 import Message, MessageSegment

from ...group.rhythm import note_group_parts
from ...runtime.log import dbg_exc
from ...speech.delivery import (
    DeliveryOutcome,
    HurryCheck,
    Sleep,
    deliver_parts,
    queued_trigger_check,
)
from ...speech.receipt import SendResult
from .outbound import PreparedOutboundMessage, PreparedSpeechParts

SendOne = Callable[[PreparedOutboundMessage, int], Awaitable[SendResult]]


def merge_prepared(parts: Sequence[PreparedOutboundMessage]) -> PreparedOutboundMessage:
    """把还没发的几条合成一条；中间用换行隔开，引用只保留在最前面。"""

    if len(parts) == 1:
        return parts[0]
    message = Message()
    records: list[dict[str, Any]] = []
    texts: list[str] = []
    for index, part in enumerate(parts):
        if index > 0:
            message += MessageSegment.text("\n")
            records.append({"type": "text", "data": {"text": "\n"}, "text": "\n", "children": [], "depth": 0})
        for segment in part.message:
            if index > 0 and segment.type == "reply":
                continue
            message += segment
        records.extend(
            record
            for record in part.segment_records
            if index == 0 or record.get("type") != "reply"
        )
        if part.normalized_text:
            texts.append(part.normalized_text)
    head = parts[0]
    return PreparedOutboundMessage(
        message=message,
        normalized_text="\n".join(texts),
        segment_records=tuple(records),
        reply_chain=head.reply_chain,
        media_refs=tuple(ref for part in parts for ref in part.media_refs),
        temporary_files=tuple(path for part in parts for path in part.temporary_files),
        speech_scene=head.speech_scene,
        quality_issues=tuple(
            dict.fromkeys(code for part in parts for code in part.quality_issues)
        ),
    )


def discard_prepared(parts: Sequence[PreparedOutboundMessage]) -> None:
    """不再发送的条目：删掉它们的临时文件（沙箱导出等），不留垃圾。"""

    for part in parts:
        for path in part.temporary_files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                dbg_exc(f"删除未发送分条的临时文件失败(忽略): {path.name}")


async def deliver_prepared(
    prepared: PreparedSpeechParts | Sequence[PreparedOutboundMessage],
    *,
    send_one: SendOne,
    delays: Sequence[float] | None = None,
    hurry: HurryCheck | None = None,
    sleep: Sleep = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    max_spread_seconds: float | None = None,
    group_id: int | None = None,
) -> DeliveryOutcome:
    if isinstance(prepared, PreparedSpeechParts):
        if delays is None:
            delays = prepared.delays
        prepared = prepared.messages
    return await deliver_parts(
        prepared, send_one=send_one, merge=merge_prepared, discard=discard_prepared,
        delays=delays, hurry=hurry, sleep=sleep, clock=clock,
        max_spread_seconds=max_spread_seconds, group_id=group_id,
    )


async def send_outbound_parts(
    bot: Any,
    group_id: int,
    raw_segments: Any,
    *,
    rhythm: object = None,
    session: Any,
    actor_user_id: int | None = None,
    source: str = "agent",
    sleep: Sleep = asyncio.sleep,
) -> DeliveryOutcome:
    """send_message 工具的分条版本：text 里有 ||| 或指定了节奏时依次发多条。

    没有分条时完全走原来的 ``send_outbound_message``（同一套校验、审计和降级）。
    分条准备失败也退回原路径，由它给出校验错误和审计。
    """

    from ...speech.plan import speech_plan_from_segments
    from ...speech.rhythm import (
        RHYTHM_AUTO,
        RHYTHM_BLOCK,
        normalize_rhythm,
        strip_break_segments,
    )
    from .capabilities import get_segment_capabilities
    from .outbound import (
        prepare_speech_parts,
        send_outbound_message,
        send_prepared_outbound,
    )

    declared = normalize_rhythm(rhythm)
    plan = None
    if isinstance(raw_segments, list) and raw_segments and all(
        isinstance(item, dict) for item in raw_segments
    ):
        plan = speech_plan_from_segments(raw_segments, scene="tool_result", rhythm=declared)
    wants_parts = plan is not None and (
        plan.part_count > 1 or plan.rhythm not in {RHYTHM_AUTO, RHYTHM_BLOCK}
    )
    if plan is None or not wants_parts:
        segments = (
            strip_break_segments(plan.segments) if plan is not None else raw_segments
        )
        single = await send_outbound_message(
            bot,
            group_id,
            segments,
            session=session,
            actor_user_id=actor_user_id,
            source=source,
        )
        if single.sent:
            note_group_parts(group_id, 1)
        return DeliveryOutcome(results=(single,), planned=1)
    caps = get_segment_capabilities(bot, group_id)
    try:
        prepared = await prepare_speech_parts(
            plan,
            session=session,
            group_id=group_id,
            actor_user_id=actor_user_id,
            allowed_segment_types=caps.allowed,
            speech_autofix=False,
        )
    except (ValueError, PermissionError, LookupError):
        single = await send_outbound_message(
            bot,
            group_id,
            strip_break_segments(plan.segments),
            session=session,
            actor_user_id=actor_user_id,
            source=source,
        )
        return DeliveryOutcome(results=(single,), planned=1)

    async def send_one(part: PreparedOutboundMessage, _index: int) -> SendResult:
        return await send_prepared_outbound(
            bot,
            group_id,
            part,
            session=session,
            actor_user_id=actor_user_id,
            source=source,
        )

    return await deliver_prepared(
        prepared,
        send_one=send_one,
        hurry=queued_trigger_check(group_id, int(str(getattr(bot, "self_id", "") or 0))),
        sleep=sleep,
        group_id=group_id,
    )
