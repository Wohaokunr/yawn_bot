# ruff: noqa: E501
"""QQ 群任务的目标解析、执行前复核和实际投递。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot_plugin_orm import get_session
from sqlalchemy import select

from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
from src.plugins.yawn_core.platform.qq_bots import get_qq_bots as get_bots
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.group.dialogue_support import persist_bot_reply
from src.plugins.yawn_core.yawn_agent.group.messages import (
    NormalizedMessage,
    SegmentNode,
)
from src.plugins.yawn_core.yawn_agent.runtime.execution_trace import (
    recent_execution_trace_summaries,
)
from src.plugins.yawn_core.yawn_agent.runtime.log import dbg
from src.plugins.yawn_core.yawn_agent.schedule.execution import (
    RESULT_CREATOR_LEFT,
    RESULT_FAILED,
    RESULT_SENT,
    RESULT_SILENT,
    RESULT_SPOKE,
    RESULT_UNKNOWN,
    RunOutcome,
    RunSnapshot,
    ScheduleRoute,
    wake_from_snapshot,
)
from src.plugins.yawn_core.yawn_agent.schedule.store import (
    clip,
)
from src.plugins.yawn_core.yawn_agent.schedule.wake import (
    WAKE_TRIGGER_SOURCE,
    scheduled_wake,
)

from .capabilities import get_segment_capabilities
from .outbound import (
    PreparedOutboundMessage,
    prepare_outbound_message,
    send_outbound_message,
    send_prepared_outbound,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.agent_scheduled_task import (
        AgentScheduledTask,
    )
    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.yawn_agent.schedule.policy import (
        ScheduleSettings,
    )


async def resolve(
    session: AsyncSession, group: BotGroup | None, task: AgentScheduledTask
) -> ScheduleRoute | None:
    del group  # QQ 的目标由群号和活跃 Bot 决定，允许旧任务缺少目录行。
    bots = [bot for bot in get_bots().values() if bot is not None]
    bot = pick_bot(
        bots, (task.bot_id, await _latest_group_bot_id(session, int(task.group_id)))
    )
    return ScheduleRoute(partial(_deliver, bot)) if bot is not None else None


async def _deliver(
    bot: Any, snapshot: RunSnapshot, settings: ScheduleSettings
) -> RunOutcome:
    member = await _member_info(bot, snapshot.group_id, snapshot.creator_user_id)
    if member is None:
        return RunOutcome(RESULT_CREATOR_LEFT, error="设任务的人已经不在群里")
    if snapshot.mode == "notify":
        return await _run_notify(bot, snapshot, settings)
    return await _run_agent(bot, snapshot, member, settings)


def _bot_id(bot: Any) -> int:
    return int(str(getattr(bot, "self_id", "") or 0))


async def _latest_group_bot_id(session: Any, group_id: int) -> int | None:
    value = await session.scalar(
        select(GroupAgentMessage.bot_id)
        .where(GroupAgentMessage.group_id == group_id)
        .order_by(GroupAgentMessage.id.desc())
        .limit(1)
    )
    return int(value) if value is not None else None


def pick_bot(bots: list[Any], preferred: tuple[int | None, ...]) -> Any | None:
    """按偏好顺序选在线的机器人：任务创建时的那个 → 群里最近活跃的 → 任意一个。"""

    for wanted in preferred:
        if wanted is None:
            continue
        for bot in bots:
            if _bot_id(bot) == wanted:
                return bot
    return bots[0] if bots else None


async def _member_info(bot: Any, group_id: int, user_id: int) -> dict[str, Any] | None:
    """设任务的人现在还在不在群里；查询本身失败（协议不支持）时按“在”处理。"""

    try:
        info = await bot.call_api("get_group_member_info", group_id=group_id, user_id=user_id, no_cache=True)
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        if any(marker in text for marker in ("不存在", "not found", "NotFound", "not a member", "retcode=100")):
            return None
        dbg(f"群 {group_id} 定时任务查询设任务成员 {user_id} 失败(按在群处理): {text[:120]}")
        return {}
    return info if isinstance(info, dict) else {}


def _wake_mentions(snapshot: RunSnapshot) -> list[int]:
    people = [snapshot.creator_user_id] if snapshot.mention_creator else []
    people.extend(item for item in snapshot.mention_user_ids if item not in people)
    return people


def mention_segments(snapshot: RunSnapshot) -> list[dict[str, Any]]:
    """到点要 @ 的成员段（不含 @全体成员，那个在 :func:`with_mention_all` 里单独加）。"""

    return [{"type": "at", "user_id": user_id} for user_id in _wake_mentions(snapshot)]


def with_mention_all(prepared: PreparedOutboundMessage) -> PreparedOutboundMessage:
    """在已经校验过的消息前面加 @全体成员。

    普通发言的出站校验禁止 @全体（防止模型滥用），这里只给定时任务在创建时已经
    查过权限的那一条提醒用。QQ 拒发（Bot 不是管理员、当天 @全体 次数用完）时
    发送状态机的结构降级会把它去掉，提醒正文照样发出去。
    """

    message = Message(MessageSegment.at("all")) + prepared.message
    records = ({"type": "at", "data": {"qq": "all"}, "text": "@全体成员"}, *prepared.segment_records)
    return replace(
        prepared,
        message=message,
        segment_records=records,
        normalized_text=f"@全体成员 {prepared.normalized_text}".strip(),
    )


async def _send_scheduled(bot: Any, snapshot: RunSnapshot, segments: list[dict[str, Any]], *, mention_all: bool) -> Any:
    async with get_session() as session:
        if mention_all:
            prepared = await prepare_outbound_message(
                segments,
                session=session,
                group_id=snapshot.group_id,
                actor_user_id=snapshot.creator_user_id,
                allowed_segment_types=get_segment_capabilities(bot, snapshot.group_id).allowed,
            )
            result = await send_prepared_outbound(
                bot,
                snapshot.group_id,
                with_mention_all(prepared),
                session=session,
                actor_user_id=snapshot.creator_user_id,
                source="scheduled_task",
            )
        else:
            result = await send_outbound_message(
                bot,
                snapshot.group_id,
                segments,
                session=session,
                actor_user_id=snapshot.creator_user_id,
                source="scheduled_task",
            )
        if result.sent:
            config = await session.get(GroupAgentConfig, snapshot.group_id)
            await persist_bot_reply(
                session,
                _bot_id(bot),
                snapshot.group_id,
                result.message_id,
                result.normalized_text,
                int(getattr(config, "raw_retention_days", 30) or 30),
                segments=result.segments,
            )
        await session.commit()
    return result


def build_wake_turn(snapshot: RunSnapshot, member: dict[str, Any]) -> tuple[Any, NormalizedMessage]:
    """合成“设任务的人把任务说明发给 Bot”的回合输入（不落库、没有 message_id）。"""

    text = snapshot.instruction
    normalized = NormalizedMessage(
        plain_text=text,
        segments=[SegmentNode(type="text", data={"text": text}, text=text)],
        # 需要提醒的人放进 mentions：本轮会开放 at 消息段（设任务的人 + 指定成员）。
        mentions=_wake_mentions(snapshot),
    )
    normalized.trigger_source = WAKE_TRIGGER_SOURCE
    normalized.trigger_signals = {"scheduled_task": True}
    sender = SimpleNamespace(
        card=str(member.get("card") or "") or snapshot.creator_name or None,
        nickname=str(member.get("nickname") or "") or snapshot.creator_name or str(snapshot.creator_user_id),
        role=str(member.get("role") or "member"),
        title=str(member.get("title") or "") or None,
    )
    creator = snapshot.creator_user_id
    event = SimpleNamespace(
        group_id=snapshot.group_id,
        message_id=None,
        user_id=creator,
        sender=sender,
        get_user_id=lambda: str(creator),
        to_me=True,
    )
    return event, normalized


async def _bot_messages_since(group_id: int, bot_id: int, since: datetime) -> list[str]:
    async with get_session() as session:
        rows = (
            await session.execute(
                select(GroupAgentMessage.normalized_text)
                .where(
                    GroupAgentMessage.group_id == group_id,
                    GroupAgentMessage.bot_id == bot_id,
                    GroupAgentMessage.user_id == bot_id,
                    GroupAgentMessage.received_at >= since,
                )
                .order_by(GroupAgentMessage.id.asc())
                .limit(8)
            )
        ).scalars().all()
    return [str(item or "") for item in rows if str(item or "").strip()]


def _wake_trace_id(group_id: int, actor_user_id: int, since: datetime) -> str | None:
    for summary in recent_execution_trace_summaries(
        group_id, trigger_source=WAKE_TRIGGER_SOURCE, actor_user_id=actor_user_id
    ):
        try:
            started = datetime.fromisoformat(str(summary.get("startedAt")))
        except ValueError:
            continue
        if started.replace(tzinfo=None) >= since - timedelta(seconds=1):
            return str(summary.get("traceId") or "") or None
    return None


async def _run_agent(bot: Any, snapshot: RunSnapshot, member: dict[str, Any], settings: ScheduleSettings) -> RunOutcome:
    from src.plugins.yawn_core.yawn_agent.group.dialogue import process_group_message

    event, normalized = build_wake_turn(snapshot, member)
    announced = await _announce_mention_all(bot, snapshot, settings) if snapshot.mention_all else False
    wake = wake_from_snapshot(snapshot, mention_all_announced=announced)
    started_at = now_beijing().replace(microsecond=0)
    bot_id = _bot_id(bot)
    with scheduled_wake(wake):
        await asyncio.wait_for(
            process_group_message(cast("Any", bot), cast("Any", event), normalized),
            timeout=settings.run_timeout_seconds,
        )
    said = await _bot_messages_since(snapshot.group_id, bot_id, started_at)
    trace_id = _wake_trace_id(snapshot.group_id, snapshot.creator_user_id, started_at)
    if said:
        return RunOutcome(RESULT_SPOKE, preview=clip(" / ".join(said), 300), trace_id=trace_id)
    return RunOutcome(RESULT_SILENT, trace_id=trace_id)


async def _run_notify(bot: Any, snapshot: RunSnapshot, settings: ScheduleSettings) -> RunOutcome:
    text = f"{settings.notify_prefix}{snapshot.instruction}".strip()
    segments = mention_segments(snapshot)
    if segments or snapshot.mention_all:
        text = f" {text}"
    segments.append({"type": "text", "text": text})
    result = await _send_scheduled(bot, snapshot, segments, mention_all=snapshot.mention_all)
    if result.sent:
        return RunOutcome(RESULT_SENT, preview=clip(result.normalized_text or text, 300))
    if result.may_have_delivered:
        return RunOutcome(RESULT_UNKNOWN, preview=clip(text, 300), error="QQ 没有返回发送回执")
    return RunOutcome(RESULT_FAILED, error=f"发送失败（{result.outcome}）")


async def _announce_mention_all(bot: Any, snapshot: RunSnapshot, settings: ScheduleSettings) -> bool:
    """agent 模式要 @全体成员 时，先由我发一句带 @全体 的开场，再唤醒 Agent 干活。

    模型自己的发言不允许 @全体（出站校验禁止），所以这一句由调度器代发；返回是否发出。
    """

    title = snapshot.title or clip(snapshot.instruction, 40)
    text = f" {settings.notify_prefix}{title}".rstrip()
    try:
        result = await _send_scheduled(bot, snapshot, [{"type": "text", "text": text}], mention_all=True)
    except Exception as exc:  # noqa: BLE001
        dbg(f"群 {snapshot.group_id} 定时任务 {snapshot.task_id} @全体开场发送失败(继续执行): {str(exc)[:120]}")
        return False
    return bool(result.sent)
