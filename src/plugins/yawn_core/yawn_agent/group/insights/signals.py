"""从平台结构提取指向与 Bot 来回，不解析正文。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from src.plugins.yawn_core.platform.qq_bots import get_qq_bots

# 一次互动的“延续”窗口：Bot 刚对某人说完话，他紧接着的下一句即使没有
# @/回复，也大概率是在接 Bot 的话；反过来 Bot 没有显式目标的发言归给
# 窗口内唯一还在等待回应的成员。
FOLLOWUP_WINDOW = timedelta(minutes=3)
EXCHANGE_WINDOW = timedelta(minutes=5)


@dataclass(slots=True)
class BondSignal:
    """一批消息里某位成员与某个 Bot 之间的结构化互动。"""

    member_to_bot: int = 0
    bot_to_member: int = 0
    exchanges: int = 0
    member_evidence: list[int] = field(default_factory=list)
    bot_evidence: list[int] = field(default_factory=list)
    days: set[str] = field(default_factory=set)
    first_at: datetime | None = None
    last_at: datetime | None = None

    @property
    def total(self) -> int:
        return self.member_to_bot + self.bot_to_member

    def touch(self, at: datetime | None) -> None:
        if at is None:
            return
        self.days.add(at.date().isoformat())
        if self.first_at is None or at < self.first_at:
            self.first_at = at
        if self.last_at is None or at > self.last_at:
            self.last_at = at


def _as_int(value: object) -> int | None:
    if type(value) is int:
        return value
    text = str(value or "").strip()
    return int(text) if text.removeprefix("-").isdecimal() else None


def mention_targets(row: Any) -> set[int]:
    """只认顶层的原生提及。正文、转发和回复链不算 @。"""

    targets: set[int] = set()
    for segment in list(getattr(row, "segments", None) or []):
        if not isinstance(segment, dict) or segment.get("type") not in {
            "at",
            "mention",
        }:
            continue
        data = segment.get("data")
        if isinstance(data, dict):
            target = _as_int(data.get("qq" if segment["type"] == "at" else "user_id"))
            if target:
                targets.add(target)
    return targets


def explicit_targets(row: Any) -> set[int]:
    """交谈对象还包括直接回复的人，不追溯更早的引用。"""
    targets = mention_targets(row)
    chain = getattr(row, "reply_chain", None) or []
    if chain and isinstance(chain[0], dict):
        target = _as_int(chain[0].get("user_id"))
        if target:
            targets.add(target)
    return targets


def relation_bot_ids(receiver_bot_id: int) -> set[int]:
    """Telegram 使用内部接收方标识，QQ 排除当前在线的所有本机 Bot。"""
    return {receiver_bot_id} if receiver_bot_id else {int(uid) for uid in get_qq_bots()}


def message_bot_ids(rows: list[Any]) -> set[int]:
    """同批消息可能由不同 Bot 收发。"""
    return {int(row.user_id) for row in rows if row.role == "bot"} | {
        int(row.bot_id) for row in rows if row.bot_id
    }


def collect_signals(  # noqa: C901, PLR0912
    rows: list[Any],
    *,
    bot_ids: set[int],
    excluded_user_ids: set[int] | frozenset[int] = frozenset(),
) -> dict[tuple[int, int], BondSignal]:
    """按时间顺序统计每对 (bot_id, user_id) 的互动；rows 需按 id 升序。

    - 成员消息 @ 或回复了 Bot：``member_to_bot``；
    - 成员在 Bot 刚对他说完话的窗口内接话：同样算 ``member_to_bot``；
    - Bot 消息 @/回复了成员：``bot_to_member``；没有显式目标时归给窗口内
      唯一还在等待回应的成员；
    - 成员找 Bot 后 Bot 在窗口内回应：``exchanges``（一来一回）。
    """

    signals: dict[tuple[int, int], BondSignal] = defaultdict(BondSignal)
    # (bot_id) -> (user_id, at)：Bot 最近一次明确对谁说话
    last_bot_target: dict[int, tuple[int, datetime]] = {}
    # 每位成员的一次呼叫只配一次回应。
    pending: dict[int, dict[int, datetime]] = defaultdict(dict)

    for row in rows:
        at = getattr(row, "received_at", None)
        user_id = int(row.user_id)
        if row.role == "bot" or user_id in bot_ids:
            bot_id = user_id if user_id in bot_ids else int(row.bot_id or user_id)
            addressed_to = explicit_targets(row)
            targets = {
                target
                for target in addressed_to
                if target not in bot_ids and target not in excluded_user_ids
            }
            # 明确回复的对象被过滤后，也不能把回复改记给旁人。
            calls = pending[bot_id]
            if not addressed_to and at is not None:
                waiting = {
                    user
                    for user, called_at in calls.items()
                    if timedelta(0) <= at - called_at <= FOLLOWUP_WINDOW
                }
                if len(waiting) == 1:
                    targets = waiting
            last_bot_target.pop(bot_id, None)
            for target in targets:
                item = signals[bot_id, target]
                item.bot_to_member += 1
                item.bot_evidence.append(int(row.id))
                item.touch(at)
                called_at = calls.get(target)
                if (
                    called_at is not None
                    and at is not None
                    and timedelta(0) <= at - called_at <= EXCHANGE_WINDOW
                ):
                    item.exchanges += 1
                    del calls[target]
                if at is not None and len(targets) == 1 and len(addressed_to) <= 1:
                    last_bot_target[bot_id] = (target, at)
            continue
        if user_id in excluded_user_ids or user_id in bot_ids:
            continue
        bot_id = int(getattr(row, "bot_id", 0) or 0)
        targets = explicit_targets(row)
        mentioned = targets & bot_ids
        addressed = bool(mentioned)
        if addressed:
            if len(mentioned) == 1:
                bot_id = next(iter(mentioned))
            elif bot_id not in mentioned:
                continue
        elif at is not None and not (targets - bot_ids):
            # 没有 @/回复任何人，且 Bot 刚对他说完话：视为接 Bot 的话。
            previous = last_bot_target.get(bot_id)
            addressed = (
                previous is not None
                and previous[0] == user_id
                and timedelta(0) <= at - previous[1] <= FOLLOWUP_WINDOW
            )
        if not addressed or not bot_id:
            continue
        item = signals[bot_id, user_id]
        item.member_to_bot += 1
        item.member_evidence.append(int(row.id))
        item.touch(at)
        if at is not None:
            pending[bot_id][user_id] = at
    return signals
