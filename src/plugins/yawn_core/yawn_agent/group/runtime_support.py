# ruff: noqa: PLR0913, TC003, TID252
"""Small runtime helpers kept out of dialogue orchestration."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from nonebot import logger
from sqlalchemy.exc import SQLAlchemyError

from ... import metrics
from ..adapters.qq.outbound import (
    PreparedOutboundMessage,
    extract_message_id,
    prepare_text_message,
)
from ..runtime.execution_trace import trace_event
from ..runtime.log import dbg_exc
from ..speech.receipt import DELIVERY_CONFIRMED_FAILURE, SendResult


async def resolve_turn_tool_capabilities(
    bot: Any,
    group_id: int,
    actor_user_id: int,
    tool_intent_text: str,
    *,
    has_reply: bool,
    has_mentions: bool,
    has_media: bool,
) -> tuple[Any, bool, frozenset[str], str]:
    """Build the minimal progressive-disclosure bootstrap capability bundle.

    critical 工具不能经 ``discover_tools`` 发现；只有当前触发消息的用户正文
    显式包含对应动作词、且调用者实时仍是群管理时，才在本轮预装其 schema。
    之后仍由 ``build_tool_schemas`` 按机器人角色/白名单过滤，并在执行时再次
    校验同一条触发消息的意图。
    """

    from ..adapters.qq.capabilities import (
        local_group_capabilities,
        probe_group_capabilities,
        user_can_manage_group,
    )
    from ..tools.executor import select_critical_tool_names, select_dialogue_tool_names

    baseline = local_group_capabilities(bot)
    bootstrap_names = select_dialogue_tool_names(
        tool_intent_text,
        has_reply=has_reply,
        has_mentions=has_mentions,
        has_media=has_media,
        allow_admin_tools=False,
    )
    critical_names = select_critical_tool_names(tool_intent_text)
    if critical_names and await user_can_manage_group(bot, group_id, actor_user_id):
        capabilities = await probe_group_capabilities(bot, group_id)
        return (
            capabilities,
            True,
            bootstrap_names | critical_names,
            "explicit_critical_intent",
        )
    return baseline, False, bootstrap_names, "progressive_bootstrap"


async def commit_tool_batch(
    session: Any,
    config: Any,
    group_id: int,
    round_index: int,
    tool_names: list[str],
    *,
    immediate: bool = False,
) -> bool:
    """Commit one regular Tool batch, or one explicitly immediate side effect."""

    try:
        await session.commit()
    except SQLAlchemyError:
        trace_event(
            "state",
            "工具轮状态提交",
            status="failed",
            detail="数据库提交失败并已回滚",
            round_index=round_index,
        )
        dbg_exc(f"群 {group_id} 工具轮状态提交失败(已回滚)")
        await session.rollback()
        # rollback 会让 config 过期；尽力异步重载，避免调用方后续读取属性时在
        # 异步引擎上触发同步惰性加载（MissingGreenlet）。调用方收到 False 后
        # 仍应结束本轮工具循环，不再依赖本轮未落库的状态。
        try:
            await session.refresh(config)
        except SQLAlchemyError:
            dbg_exc(f"群 {group_id} 工具轮提交失败后重载配置失败(忽略)")
        return False
    await session.refresh(config)
    trace_event(
        "state",
        "工具轮状态提交",
        output={
            "tools": list(dict.fromkeys(tool_names)),
            "immediate": immediate,
        },
        round_index=round_index,
    )
    return True


async def abort_after_commit_failure(
    send_unless_expired: Any,
    notice: str,
    bot: Any,
    group_id: int,
    *,
    enqueued_at: float | None,
    message_id: Any,
    sent: bool,
) -> None:
    """工具批次提交失败后安全结束本轮，不再读取已回滚的 ORM 状态。

    已发送过用户可见消息时直接结束，避免重复发送；否则只补一条收尾提示。
    """

    trace_event(
        "state",
        "工具循环中止",
        status="degraded",
        detail="工具批次提交失败，结束本轮以免读取已回滚状态",
    )
    if sent:
        return
    await send_unless_expired(
        bot,
        group_id,
        notice,
        enqueued_at,
        label="工具收尾",
        message_id=message_id,
    )


def accumulate_turn_usage(
    total: dict[str, int],
    result: Any,
    *,
    cache_usage: ContextVar[tuple[int, int]] | None = None,
) -> dict[str, Any]:
    """Aggregate provider-reported token usage across one dialogue turn."""

    total["rounds"] = total.get("rounds", 0) + 1
    fields = (
        ("prompt_tokens", "input"),
        ("completion_tokens", "output"),
        ("cached_tokens", "cached"),
        ("cache_miss_tokens", "cache_miss"),
    )
    current: dict[str, int | None] = {}
    try:
        for field, source in fields:
            raw = getattr(result, field, None)
            value = int(raw) if isinstance(raw, int) and raw >= 0 else None
            current[field] = value
            if value is None:
                continue
            total[field] = total.get(field, 0) + value
            if value > 0:
                metrics.record_ai_tokens("agent_dialogue_turn", source, value)
    except Exception:  # noqa: BLE001
        dbg_exc("累计 Agent 回合 token 指标失败(忽略)")
    if cache_usage is not None:
        cache_usage.set(
            (
                total.get("cached_tokens", 0),
                total.get("cache_miss_tokens", 0),
            )
        )
    return {
        "request": current,
        "turn": {
            "rounds": total.get("rounds", 0),
            **{field: total.get(field, 0) for field, _source in fields},
        },
    }


def trace_prompt_shape(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Return useful prompt diagnostics without retaining the full prompt."""

    roles: dict[str, int] = {}
    text_chars = 0
    media_blocks = 0
    tool_call_messages = 0
    for message in messages:
        role = str(message.get("role") or "unknown")
        roles[role] = roles.get(role, 0) + 1
        if message.get("tool_calls"):
            tool_call_messages += 1
        content = message.get("content")
        if isinstance(content, str):
            text_chars += len(content)
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    text_chars += len(str(block.get("text") or ""))
                elif str(block.get("type") or "").startswith("image"):
                    media_blocks += 1
    return {
        "roles": roles,
        "text_chars": text_chars,
        "media_blocks": media_blocks,
        "tool_call_messages": tool_call_messages,
    }


def visible_tool_send_ends_turn(result: dict[str, Any]) -> bool:
    return result.get("sent") is True or result.get("stop_delivery") is True


async def send_unless_expired(
    bot: Any,
    group_id: int,
    message: str | PreparedOutboundMessage,
    enqueued_at: float | None,
    *,
    label: str,
    sender: Any,
    expiry_checker: Any,
    cancel_wait: Any = None,
    cancel_wait_notice: bool = True,
    message_id: Any = None,
    session: Any = None,
    actor_user_id: int | None = None,
    source: str = "dialogue",
) -> SendResult:
    """Send one visible message with trigger-expiry and wait-notice guards."""

    del message_id
    if cancel_wait_notice and cancel_wait is not None:
        cancel_wait()
    if enqueued_at is not None and expiry_checker(enqueued_at):
        trace_event(
            "outbound",
            label,
            status="skipped",
            output={"sent": False, "reason": "trigger_expired"},
            detail="触发消息在队列/群锁等待期间过期，取消用户可见发送",
        )
        return SendResult(
            sent=False,
            message_id=None,
            normalized_text="",
            segment_types=(),
            outcome="expired",
            delivery_state=DELIVERY_CONFIRMED_FAILURE,
        )
    prepared = prepare_text_message(message) if isinstance(message, str) else message
    try:
        return await sender(
            bot,
            group_id,
            prepared,
            session=session,
            actor_user_id=actor_user_id,
            source=source,
        )
    except Exception:  # noqa: BLE001
        logger.warning("群聊 Agent 发送群消息失败: %s", group_id)
        dbg_exc(f"群 {group_id} {label}失败")
        return SendResult(
            sent=False,
            message_id=None,
            normalized_text=prepared.normalized_text,
            segment_types=(),
            outcome="send_failed",
            delivery_state=DELIVERY_CONFIRMED_FAILURE,
        )


__all__ = [
    "accumulate_turn_usage",
    "commit_tool_batch",
    "extract_message_id",
    "resolve_turn_tool_capabilities",
    "send_unless_expired",
    "trace_prompt_shape",
    "visible_tool_send_ends_turn",
]
