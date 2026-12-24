# ruff: noqa: TID252, PLR0913
"""私聊后台调度。用户委托的提醒优先，免打扰只约束可选的主动发言。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any

from nonebot import logger

from src.plugins.yawn_core.private_chat_bridge import (
    auto_paused,
    private_turn_lock,
)

from ...runtime.log import dbg_exc
from .. import schedule as ps
from .. import store
from ..history import record_outgoing
from .gates import agent_on, clock_from
from .greetings import (
    CheckinProbe,
    claim_greeting,
    unchecked_groups,
)

Sender = Callable[[int, str], Awaitable[bool]]
Recorder = Callable[[int, str, datetime], Awaitable[None]]
Waker = Callable[[int, "ps.Firing", Callable[[], bool]], Awaitable[str]]


async def run_tick(
    now: datetime,
    send: Sender,
    *,
    unchecked: CheckinProbe = unchecked_groups,
    record: Recorder = record_outgoing,
    wake: Waker | None = None,
) -> int:
    """扫描一遍，返回发出的消息条数（提醒、替他办完的回合、主动消息）。"""

    if not agent_on():
        return 0
    clock = clock_from(now)
    sent = 0
    for user_id in store.known_user_ids():
        if not agent_on():
            break
        try:
            snapshot = store.load(user_id, existing=True)
            if snapshot["reminders"]:
                firings = store.update(
                    user_id, partial(_claim_scoped_firings, now=clock()), existing=True
                )
                for firing, item in firings:
                    sent += await _run_firing(
                        user_id, firing, clock(), send, record, wake, item
                    )
                if firings:
                    continue
            if text := await claim_greeting(user_id, snapshot, clock(), unchecked):
                async with private_turn_lock(user_id):
                    sent += await _send_and_record(user_id, text, clock(), send, record)
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊调度处理用户 {user_id} 失败")
    return sent


async def _send_and_record(
    user_id: int, text: str, now: datetime, send: Sender, record: Recorder
) -> bool:
    try:
        if not await send(user_id, text):
            return False
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊通知发送异常 用户 {user_id}")
        return False
    try:
        await record(user_id, text, now)
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊通知已发送但入库失败 用户 {user_id}")
    return True


def _firing_fallback_text(firing: ps.Firing) -> str:
    if firing.mode == "notify":
        return ps.notify_text(firing)
    return f"⏰ 到点了{ps.late_note(firing.late)}：{firing.content}"


def _claim_scoped_firings(
    record: dict[str, Any], now: datetime
) -> list[tuple[ps.Firing, dict[str, Any]]]:
    firings = ps.collect_due(record, now)
    return [
        (firing, deepcopy(store.find(record, "reminders", firing.item_id) or {}))
        for firing in firings
    ]


def _is_current_firing(
    record: dict[str, Any] | None, firing: ps.Firing, snapshot: dict[str, Any]
) -> bool:
    return (
        record is not None
        and store.find(record, "reminders", firing.item_id) == snapshot
    )


def _settle_current_firing(
    record: dict[str, Any],
    *,
    firing: ps.Firing,
    snapshot: dict[str, Any],
    result: str,
    now: datetime,
    retry_limit: int = 0,
) -> str:
    if not _is_current_firing(record, firing, snapshot):
        return result
    return ps.finish(record, firing, result, now, retry_limit=retry_limit)


_FiringGate = Callable[[], Awaitable[bool]]
_ScopedSend = Callable[[str, _FiringGate], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class ScopedWakeText:
    text: str
    may_send: _FiringGate


@dataclass(frozen=True, slots=True)
class ScopedWakeDelivery:
    deliver: Callable[[_FiringGate, _ScopedSend], Awaitable[tuple[bool, str]]]


_ScopedWake = str | ScopedWakeText | ScopedWakeDelivery | None


async def _send_scoped_wake(
    firing: ps.Firing,
    output: _ScopedWake,
    current: _FiringGate,
    send: _ScopedSend,
) -> tuple[bool, str]:
    if isinstance(output, ScopedWakeDelivery):
        return await output.deliver(current, send)
    guard: _FiringGate = current
    if isinstance(output, ScopedWakeText):
        protected = output

        async def guarded() -> bool:
            return await current() and await protected.may_send()

        if await guarded():
            output = protected.text
            guard = guarded
        else:
            output = None
    delivered = await send(output or _firing_fallback_text(firing), guard)
    if not delivered:
        return False, "unconfirmed"
    return True, "done" if output else "fallback"


async def run_scoped_private_notifications(  # noqa: C901
    update: ps.ReminderRecordUpdate,
    now: datetime,
    before_attempt: _FiringGate,
    send: _ScopedSend,
    *,
    read: Callable[[], dict[str, Any] | None],
    wake_text: Callable[
        [ps.Firing, Mapping[str, Any], _FiringGate], Awaitable[_ScopedWake]
    ]
    | None = None,
    agent_turn: Callable[[], AbstractAsyncContextManager[Any]] = nullcontext,
) -> int:
    """Process an authorized record without sending or settling superseded firings."""
    if not await before_attempt():
        return 0
    sent = 0
    for firing, snapshot in update(partial(_claim_scoped_firings, now=now)):
        matches = partial(_is_current_firing, firing=firing, snapshot=snapshot)

        async def current(
            match: Callable[[dict[str, Any] | None], bool] = matches,
        ) -> bool:
            return await before_attempt() and match(read())

        result = "unconfirmed"
        delivered = False
        if await current():
            if firing.mode == "notify":
                delivered = await send(_firing_fallback_text(firing), current)
                if delivered:
                    result = "sent"
            elif firing.mode == "agent" and wake_text is not None:
                async with agent_turn():
                    if await current():
                        try:
                            text = await wake_text(firing, snapshot, current)
                        except Exception:  # noqa: BLE001
                            logger.warning("私聊定时回合异常，改用原文提醒")
                            text = None
                        if await current():
                            delivered, result = await _send_scoped_wake(
                                firing, text, current, send
                            )

        update(
            partial(
                _settle_current_firing,
                firing=firing,
                snapshot=snapshot,
                result=result,
                now=now,
            )
        )
        sent += int(delivered)
    return sent


async def _run_firing(  # noqa: PLR0917
    user_id: int,
    firing: ps.Firing,
    now: datetime,
    send: Sender,
    record: Recorder,
    wake: Waker | None,
    snapshot: dict[str, Any],
) -> int:
    """执行一条到点的私聊提醒并写回结果；返回送达条数。

    agent 模式交给私聊回合去办；他用 /退出 暂停了或回合没办成时退回发提醒原文，
    保证他至少收到。发不出去时按退避重试，不再像以前那样直接丢掉。
    """

    from ...schedule.policy import load_settings, record_private_usage

    def current() -> bool:
        return agent_on() and _is_current_firing(store.load(user_id), firing, snapshot)

    def can_wake() -> bool:
        return (
            current()
            and not auto_paused(user_id)
            and load_settings().private_agent_mode
        )

    settings = load_settings()
    result = "failed"
    delivered = 0
    # 同一次触发只执行一次代办，投递失败时仅重发原文，防止重复执行写操作。
    if (
        firing.mode == "agent"
        and not firing.attempt
        and wake is not None
        and can_wake()
    ):
        try:
            result = await wake(user_id, firing, can_wake)
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊用户 {user_id} 定时代办回合失败，改发提醒")
            result = "fallback_needed"
        if result == "done":
            delivered = 1
    if result not in {"done", "unconfirmed"}:
        text = _firing_fallback_text(firing)
        if not current():
            return 0
        if await _send_and_record(user_id, text, now, send, record):
            delivered = 1
            result = "sent" if firing.mode == "notify" else "fallback"
        else:
            result = "failed"
    try:
        final = store.update(
            user_id,
            partial(
                _settle_current_firing,
                firing=firing,
                snapshot=snapshot,
                result=result,
                now=now,
                retry_limit=settings.private_retry_limit,
            ),
            existing=True,
        )
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊提醒结果写回失败 用户 {user_id}")
        final = result
    record_private_usage(final)
    return delivered
