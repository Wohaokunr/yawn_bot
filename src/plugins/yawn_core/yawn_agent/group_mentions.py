"""Shared group Agent rules for one observed member-to-member mention."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.plugins.yawn_core.data_models.agent_memory import AgentRelation

if TYPE_CHECKING:
    from datetime import datetime

RELATION_MENTION_TYPE = "mentions"


def observe_mention(
    group_id: int,
    pair: tuple[int, int],
    now: datetime,
    *,
    edge: AgentRelation | None,
) -> AgentRelation:
    """Update the same edge without overwriting a curated relationship."""
    if edge is None:
        return AgentRelation(
            group_id=group_id,
            subject_user_id=pair[0],
            object_user_id=pair[1],
            relation_type=RELATION_MENTION_TYPE,
            source_kind="mention",
            confidence=0.55,
            evidence_count=1,
            last_seen_at=now,
        )
    if edge.source_kind not in ("manual", "agent"):
        edge.evidence_count += 1
        edge.confidence = min(1.0, edge.confidence + 0.02)
    edge.last_seen_at = now
    return edge
