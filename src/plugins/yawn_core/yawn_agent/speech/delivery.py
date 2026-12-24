# ruff: noqa: TID252, PLR0913, PLR0917, C901, PLR0912, PLR0915
"""按节奏把几条消息依次发出去：第一条马上发，后面每条前停一会儿“打字”。

发送本身仍然只走调用方给的 ``send_one``（对话路径是带过期检查的
``send_unless_expired``，主动/续聊是 ``send_prepared_outbound``），本模块只管：

- 按 ``speech_rhythm`` 算好的停顿依次发送，总时长有硬上限；
- 发送期间群里又有人在排队找 Bot（或调用方说“该收尾了”）时，不再慢慢打字，
  把剩下的几条合成一条立刻发完——信息不丢，也不让下一位干等；
- 任何一条确认失败或回执不确定就停下，剩下的不再发，临时文件一并清理；
- 返回逐条结果，供调用方逐条落库（每条都有自己的 message_id，撤回、引用都对得上）。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from ..group.rhythm import note_group_parts
from ..runtime.execution_trace import trace_event
from ..runtime.log import dbg, dbg_exc
from .receipt import DELIVERY_CONFIRMED_FAILURE, DELIVERY_UNKNOWN, SendResult
from .rhythm import rhythm_settings

Part = TypeVar("Part")
HurryCheck = Callable[[], bool]
Sleep = Callable[[float], Awaitable[Any]]

STOP_SEND_FAILED = "send_failed"
STOP_DELIVERY_UNKNOWN = "delivery_unknown"
STOP_EXCEPTION = "exception"
HURRY_QUEUE = "queued_trigger"
HURRY_SPREAD = "spread_limit"


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    """一次分条发送的结果；``results`` 与真正尝试过的消息一一对应。"""

    results: tuple[SendResult, ...]
    planned: int
    hurried: str | None = None
    flushed: int = 0
    stopped: str | None = None
    waited_seconds: float = 0.0

    @property
    def first(self) -> SendResult | None:
        return self.results[0] if self.results else None

    @property
    def ends_turn(self) -> bool:
        first = self.first
        return bool(first is not None and first.ends_turn)

    @property
    def delivered(self) -> tuple[SendResult, ...]:
        return tuple(item for item in self.results if item.sent)

    @property
    def visible_text(self) -> str:
        """所有可能已送达的条目拼起来，作为“这一轮 Bot 说了什么”。"""

        return "\n".join(
            item.normalized_text
            for item in self.results
            if item.may_have_delivered and item.normalized_text
        )

    def combined(self) -> SendResult:
        """给只认一条 SendResult 的老调用方：首条的投递状态 + 全部文本。"""

        first = self.first
        if first is None:
            return SendResult(
                sent=False,
                message_id=None,
                normalized_text="",
                segment_types=(),
                outcome="not_sent",
                delivery_state=DELIVERY_CONFIRMED_FAILURE,
            )
        if len(self.results) == 1:
            return first
        delivered = [item for item in self.results if item.may_have_delivered]
        return replace(
            first,
            normalized_text=self.visible_text,
            segment_types=tuple(
                kind for item in delivered for kind in item.segment_types
            ),
            segments=tuple(seg for item in delivered for seg in item.segments),
            media_refs=tuple(ref for item in delivered for ref in item.media_refs),
            outcome=first.outcome if self.stopped is None else "partial",
        )

    def trace_payload(self) -> dict[str, Any]:
        return {
            "planned": self.planned,
            "attempted": len(self.results),
            "delivered": len(self.delivered),
            "hurried": self.hurried,
            "flushed": self.flushed,
            "stopped": self.stopped,
            "waited_seconds": round(self.waited_seconds, 3),
            "message_ids": [item.message_id for item in self.results],
        }


async def deliver_parts(
    prepared: Sequence[Part],
    *,
    send_one: Callable[[Part, int], Awaitable[SendResult]],
    merge: Callable[[Sequence[Part]], Part],
    discard: Callable[[Sequence[Part]], None] | None = None,
    delays: Sequence[float] | None = None,
    hurry: HurryCheck | None = None,
    sleep: Sleep = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    max_spread_seconds: float | None = None,
    group_id: int | None = None,
) -> DeliveryOutcome:
    """依次发送；第一条的异常原样抛出（调用方原有的失败处理不变）。"""

    messages = list(prepared)
    planned_delays = list(delays or ())
    if len(planned_delays) != len(messages):
        planned_delays = [0.0 for _ in messages]
    planned_count = len(messages)
    spread_cap = (
        rhythm_settings().max_spread_seconds
        if max_spread_seconds is None
        else max(0.0, max_spread_seconds)
    )
    results: list[SendResult] = []
    hurried: str | None = None
    flushed = 0
    stopped: str | None = None
    waited = 0.0
    index = 0
    while index < len(messages):
        current = messages[index]
        if index > 0:
            reason = _hurry_reason(hurry)
            delay = max(0.0, float(planned_delays[index]))
            if reason is None and waited + delay > spread_cap + 1e-6:
                reason = HURRY_SPREAD
            if reason is None and delay > 0:
                started = clock()
                await sleep(delay)
                waited += max(0.0, clock() - started) or delay
                reason = _hurry_reason(hurry)
            if reason is not None:
                hurried = reason
                rest = messages[index:]
                flushed = len(rest) if len(rest) > 1 else 0
                current = merge(rest)
                messages = [*messages[:index], current]
        try:
            result = await send_one(current, index)
        except Exception:
            if index == 0:
                if discard:
                    discard(messages[1:])
                raise
            dbg_exc(f"群 {group_id} 分条第 {index + 1} 条发送异常,停止后续")
            stopped = STOP_EXCEPTION
            break
        results.append(result)
        if not result.ends_turn:
            stopped = STOP_SEND_FAILED
            break
        if result.delivery_state == DELIVERY_UNKNOWN and index < len(messages) - 1:
            # 回执不确定说明连接在抖：别再接着刷，宁可少说半句也不重复。
            stopped = STOP_DELIVERY_UNKNOWN
            break
        index += 1
    if stopped and discard:
        discard(messages[index + 1 :])
    outcome = DeliveryOutcome(
        results=tuple(results),
        planned=planned_count,
        hurried=hurried,
        flushed=flushed,
        stopped=stopped,
        waited_seconds=waited,
    )
    if outcome.results and outcome.results[0].sent:
        # 记“模型这次打算发几条”（不受排队合并影响），用来发现条数套模板。
        note_group_parts(group_id, outcome.planned)
    if outcome.planned > 1:
        trace_event(
            "outbound",
            "分条发送",
            status=(
                "success"
                if stopped is None
                else ("degraded" if outcome.ends_turn else "failed")
            ),
            output=outcome.trace_payload(),
            detail=_detail(outcome),
        )
        dbg(f"群 {group_id} 分条发送: {outcome.trace_payload()}")
    return outcome


def _hurry_reason(hurry: HurryCheck | None) -> str | None:
    if hurry is None:
        return None
    try:
        return HURRY_QUEUE if hurry() else None
    except Exception:  # noqa: BLE001
        dbg_exc("分条发送的收尾检查失败(按不催处理)")
        return None


def _detail(outcome: DeliveryOutcome) -> str:
    if outcome.stopped == STOP_SEND_FAILED:
        return f"第 {len(outcome.results)} 条发送失败，后面的不再发"
    if outcome.stopped == STOP_DELIVERY_UNKNOWN:
        return "有一条回执不确定，为避免重复刷屏停止后续分条"
    if outcome.stopped == STOP_EXCEPTION:
        return "分条发送中途异常，已停止后续"
    if outcome.hurried == HURRY_QUEUE:
        return "群里有人在排队找 Bot，剩下的分条合成一条立刻发完"
    if outcome.hurried == HURRY_SPREAD:
        return "分条停顿超过总时长上限，剩下的合成一条发完"
    return f"按节奏分 {outcome.planned} 条发完"


async def persist_delivered(
    outcome: DeliveryOutcome,
    persist: Callable[..., Awaitable[None]],
    session: Any,
    bot_id: int,
    group_id: int,
    retention_days: int,
) -> int:
    """逐条落库 Bot 自己的发言；返回落库条数。投递未知的条目不写历史。"""

    count = 0
    for result in outcome.results:
        if not result.sent:
            continue
        await persist(
            session,
            bot_id,
            group_id,
            result.message_id,
            result.normalized_text,
            retention_days,
            segments=result.segments,
            reply_chain=result.reply_chain,
            forward_tree=result.forward_tree,
            media_refs=result.media_refs,
        )
        count += 1
    return count


def queued_trigger_check(group_id: int, bot_id: int | None) -> HurryCheck:
    """群队列里有新的触发在等 → 该收尾了。"""

    from ..group.collector import queue_size

    def check() -> bool:
        return queue_size(group_id, bot_id) > 0

    return check


__all__ = [
    "HURRY_QUEUE",
    "HURRY_SPREAD",
    "STOP_DELIVERY_UNKNOWN",
    "STOP_EXCEPTION",
    "STOP_SEND_FAILED",
    "DeliveryOutcome",
    "deliver_parts",
    "persist_delivered",
    "queued_trigger_check",
]
