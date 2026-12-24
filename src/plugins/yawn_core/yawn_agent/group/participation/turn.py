"""调度与执行之间只传不可变事实，权限、额度和冷却始终重读。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from datetime import datetime

    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
    from src.plugins.yawn_core.yawn_agent.adapters.qq.outbound import (
        PreparedOutboundMessage,
        PreparedSpeechParts,
    )
    from src.plugins.yawn_core.yawn_agent.group.conversation import ConversationBatch
    from src.plugins.yawn_core.yawn_agent.group.idle_warmup import WarmupState
    from src.plugins.yawn_core.yawn_agent.speech.plan import SpeechPlan

    from .window import Window


def context_version(config: GroupAgentConfig) -> tuple[int, int, datetime | None]:
    """清空上下文、切换群人设或刚有过新回复后，原草稿即作废。"""
    return config.context_epoch, config.persona_version, config.last_agent_at


@dataclass(frozen=True, slots=True)
class Candidate:
    group_id: int
    bot_id: int
    window: Window | None = None
    batch: ConversationBatch | None = None

    @property
    def scene(self) -> str:
        if self.batch:
            return "followup"
        return "active" if self.window else "warmup"

    @property
    def turn(self) -> int:
        return self.batch.bot_turns + 1 if self.batch else 1

    @property
    def actor(self) -> int | None:
        if self.window:
            return self.window.actor
        return self.batch.user_ids[0] if self.batch and self.batch.user_ids else None

    @property
    def message_id(self) -> int | None:
        if self.window:
            return self.window.message_id
        if self.batch and self.batch.message_ids:
            return self.batch.message_ids[-1]
        return None


@dataclass(frozen=True, slots=True)
class Admission:
    config: GroupAgentConfig
    anchor: int | None
    facts: dict[str, Any]
    warmup: WarmupState | None = None

    @property
    def version(self) -> tuple[Any, ...]:
        return (self.anchor, *context_version(self.config))


@dataclass(frozen=True, slots=True)
class Draft:
    plan: SpeechPlan
    action: str
    reason: str
    prepared: PreparedSpeechParts | PreparedOutboundMessage | None = None
    error_code: str | None = None
