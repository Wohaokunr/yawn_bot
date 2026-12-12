"""Native text port into the existing group dialogue prompt and loop."""

from __future__ import annotations

import time
from contextlib import AsyncExitStack, nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING

from src.plugins.yawn_core import deepseek
from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig

from . import dialogue as shared
from .context import build_current_turn
from .schedule_wake import (
    WAKE_TRIGGER_SOURCE,
    current_wake,
    scheduled_wake,
    wake_prompt_payload,
)
from .telegram_group_schedule_wake import (
    SCHEDULED_EXPLICIT_BINDINGS,
    scheduled_read_plan,
)
from .tool_registry import CRITICAL_TOOLS
from .tool_router import has_explicit_critical_intent

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager
    from typing import Any

    from .context import CurrentTurn
    from .schedule_wake import ScheduledWake
    from .tool_execution import NativeGroupReader


async def process_native_group_text(  # noqa: C901, PLR0913 - explicit text and context ports
    config: GroupAgentConfig,
    current: CurrentTurn,
    *,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
    send: Callable[[str], Awaitable[None]],
    load_context: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
    group_reader: NativeGroupReader | None = None,
    tool_session: Callable[[], AbstractAsyncContextManager[Any]] = nullcontext,
) -> None:
    """Use the existing group prompt, model and loop with only a native text port."""
    group_id = int(config.group_id)
    if current.trigger == WAKE_TRIGGER_SOURCE:
        wake = current_wake()
        explicit = scheduled_read_plan(current.content)
        names = explicit.names if explicit else frozenset()
        if (
            wake is None or wake.group_id != group_id
            or wake.creator_user_id != current.user_id
            or current.message_id is not None
            or bool(names) != (group_reader is not None)
            or (
                group_reader is not None
                and (
                    not names or group_reader.tools != names
                    or set(group_reader.bindings) != names & SCHEDULED_EXPLICIT_BINDINGS
                    or any(
                        port.propose_only for port in group_reader.bindings.values()
                    )
                )
            )
        ):
            return
    async with (
        shared.group_lock(group_id, bot_id),
        tool_session() as session,
        AsyncExitStack() as stack,
    ):
        stack.enter_context(
            deepseek.dialogue_turn(
                "telegram", enabled=deepseek.config.deepseek_telegram_group
            )
        )
        if not await allowed():
            return
        if group_reader is not None:
            if not await group_reader.allowed():
                group_reader = None
            elif session is not None:
                live_config = await session.get(GroupAgentConfig, group_id)
                if live_config is None:
                    return
                config = live_config
        normalized = shared.NormalizedMessage(
            current.content, [], trigger_source=current.trigger
        )
        model = shared.resolve_llm_request("agent_dialogue").model
        context = (
            await load_context(model)
            if load_context
            else {"group": {"name": "Telegram"}}
        )
        if load_context is not None and not await allowed():
            return
        if (
            current.trigger == WAKE_TRIGGER_SOURCE
            and (wake_facts := wake_prompt_payload(group_id))
        ):
            context = {**context, "scheduled_wake": wake_facts}
        proposals = bool(
            group_reader
            and any(port.propose_only for port in group_reader.bindings.values())
        )
        capabilities = shared.BotGroupCapabilities(
            role="admin",
            can_manage=proposals,
            actions=group_reader.actions if group_reader is not None else frozenset(),
        )
        names = group_reader.tools if group_reader is not None else frozenset()
        names = frozenset(
            name
            for name in names
            if name not in CRITICAL_TOOLS
            or has_explicit_critical_intent(name, current.content)
        )
        allowlist = frozenset(config.tool_allowlist or ())
        tools = shared.build_tool_schemas(
            capabilities,
            include_names=names,
            native_group=group_reader,
            allow_admin_tools=proposals,
            privileged_allowlist=set(allowlist),
        )
        round_limit = (
            shared.dialogue_tool_round_limit(names)
            if group_reader and group_reader.bindings else 2
        ) if tools else 1
        if current.trigger == WAKE_TRIGGER_SOURCE and tools:
            # Native text permits two calls per round; include the final reply
            # and one recovery round for an invalid call without widening access.
            round_limit = max(round_limit, (len(names) + 1) // 2 + 2)
        turn = shared._DialogueTurn(
            bot=None,
            normalized=normalized,
            session=session,
            config=config,
            enqueued_at=None,
            group_id=group_id,
            bot_id=bot_id,
            actor_user_id=current.user_id,
            message_id=current.message_id,
            model=model,
            context=context,
            capabilities=capabilities,
            allow_admin_tools=proposals,
            selected_tool_names=names,
            capability_source="native_group_text",
            message_segment_types=frozenset(),
            tools=tools,
            round_limit=round_limit,
            media_inputs=[],
            media_blocks=[],
            media_diagnostics=[],
            cached_captions=[],
            media_digests=[],
            user_prompt=current.content,
            current_turn=current,
            native_text_send=send,
            deadline=time.monotonic() + shared.turn_budget.turn_seconds(tools),
        )
        if group_reader is not None:
            turn.tool_context = shared.ToolExecutionContext(
                bot=None,
                group_id=group_id,
                actor_user_id=current.user_id,
                session=session,
                capabilities=capabilities,
                actor_can_manage=proposals,
                current_intent_text=current.content,
                privileged_allowlist=allowlist,
                native_group_reader=group_reader,
            )
            turn.discovery_guard = shared.DiscoveryRoundGuard(set(names))
        turn.rebuild_messages()
        token = shared._TOOL_ROUND_COUNT.set(0)
        cache_token = shared._TURN_PROVIDER_CACHE_USAGE.set((0, 0))
        try:
            await shared._run_turn(turn)
        finally:
            shared._TOOL_ROUND_COUNT.reset(token)
            shared._TURN_PROVIDER_CACHE_USAGE.reset(cache_token)



async def run_native_scheduled_group_text(  # noqa: PLR0913 - scoped delivery port
    config: GroupAgentConfig,
    wake: ScheduledWake,
    instruction: str,
    *,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
    send: Callable[[str], Awaitable[None]],
    load_context: Callable[[str, CurrentTurn], Awaitable[dict[str, Any]]] | None = None,
    group_reader: NativeGroupReader | None = None,
) -> None:
    """Deliver one authorized text-only group wake through the original Agent turn.

    The caller owns the scheduler lease and native membership/target check. This
    port neither creates a Telegram event nor records a synthetic user message.
    """
    if not config.enabled or int(config.group_id) != wake.group_id:
        return

    async def guarded_send(text: str) -> None:
        if await allowed():
            await send(text)

    current = build_current_turn(
        message_id=None, user_id=wake.creator_user_id, name=wake.creator_name,
        role="member", title=None, content=instruction,
        trigger=WAKE_TRIGGER_SOURCE, received_at=None,
    )

    async def load_wake_context(model: str) -> dict[str, Any]:
        if load_context is None:
            return {"group": {"name": "Telegram"}}
        return await load_context(model, current)

    # The text-only transport does not claim delivery of native mentions.
    native_wake = replace(
        wake, mention_creator=False, mention_user_ids=(), mention_all_announced=False,
        # Do not replay text derived from earlier turns under older consent.
        previous_output="",
    )
    with scheduled_wake(native_wake):
        await process_native_group_text(
            config, current, bot_id=bot_id, allowed=allowed, send=guarded_send,
            load_context=load_wake_context if load_context is not None else None,
            group_reader=group_reader,
        )
