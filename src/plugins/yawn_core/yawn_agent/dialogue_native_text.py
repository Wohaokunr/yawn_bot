"""Native text port into the existing group dialogue prompt and loop."""

from __future__ import annotations

import time
from contextlib import AsyncExitStack, nullcontext
from typing import TYPE_CHECKING

from src.plugins.yawn_core import deepseek
from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig

from . import dialogue as shared
from .tool_registry import CRITICAL_TOOLS
from .tool_router import has_explicit_critical_intent

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager
    from typing import Any

    from .context import CurrentTurn
    from .tool_execution import NativeGroupReader


async def process_native_group_text(  # noqa: PLR0913 - explicit text and context ports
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
            round_limit=(
                shared.dialogue_tool_round_limit(names)
                if group_reader and group_reader.bindings
                else 2
            )
            if tools
            else 1,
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
