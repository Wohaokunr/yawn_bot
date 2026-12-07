"""Native text port into the existing group dialogue prompt and loop."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from . import dialogue as shared

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from typing import Any

    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig

    from .context import CurrentTurn


async def process_native_group_text(  # noqa: PLR0913 - explicit text and context ports
    config: GroupAgentConfig,
    current: CurrentTurn,
    *,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
    send: Callable[[str], Awaitable[None]],
    load_context: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
) -> None:
    """Use the existing group prompt, model and loop with only a native text port."""
    group_id = int(config.group_id)
    async with shared.group_lock(group_id, bot_id):
        if not await allowed():
            return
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
        turn = shared._DialogueTurn(
            bot=None,
            normalized=normalized,
            session=None,
            config=config,
            enqueued_at=None,
            group_id=group_id,
            bot_id=bot_id,
            actor_user_id=current.user_id,
            message_id=current.message_id,
            model=model,
            context=context,
            capabilities=shared.BotGroupCapabilities(
                role="admin", can_manage=False, actions=frozenset()
            ),
            allow_admin_tools=False,
            selected_tool_names=frozenset(),
            capability_source="native_group_text",
            message_segment_types=frozenset(),
            tools=[],
            round_limit=1,
            media_inputs=[],
            media_blocks=[],
            media_diagnostics=[],
            cached_captions=[],
            media_digests=[],
            user_prompt=current.content,
            current_turn=current,
            native_text_send=send,
            deadline=time.monotonic() + shared.turn_budget.turn_seconds([]),
        )
        turn.rebuild_messages()
        token = shared._TOOL_ROUND_COUNT.set(0)
        cache_token = shared._TURN_PROVIDER_CACHE_USAGE.set((0, 0))
        try:
            await shared._run_turn(turn)
        finally:
            shared._TOOL_ROUND_COUNT.reset(token)
            shared._TURN_PROVIDER_CACHE_USAGE.reset(cache_token)
