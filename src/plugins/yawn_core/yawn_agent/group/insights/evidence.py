"""整理本批成员关系。原生提及和模型判断不共享证据。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.plugins.yawn_core.data_models.agent_memory import AgentRelation
from src.plugins.yawn_core.yawn_agent.memory.hygiene import sanitize_fact

from .relations import (
    RELATION_MENTION_TYPE,
    normalize_relation_type,
    relation_pair_key,
)
from .signals import explicit_targets, mention_targets
from .storage import existing_relations

if TYPE_CHECKING:
    from datetime import datetime

    from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage

    from .relations import RelationKey


class _RelationCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_user_id: int
    object_user_id: int
    type: str = Field(min_length=1, max_length=32)
    note: str = Field(default="", max_length=200)
    evidence_message_ids: list[int] = Field(default_factory=list, max_length=50)
    confidence: float = Field(default=0.5, ge=0, le=1)


@dataclass(slots=True)
class Observation:
    """一对成员、一个类型在本批只更新一次。证据键是库内消息行号。"""

    timestamps: dict[int, datetime] = field(default_factory=dict)
    confidence: float = 0
    note: str = ""


def collect_observations(
    rows: list[GroupAgentMessage],
    candidates: object,
    *,
    member_ids: set[int],
    capture_mentions: bool,
) -> dict[RelationKey, Observation]:
    messages = {row.id: row for row in rows if row.user_id in member_ids}
    speakers = {row.user_id for row in messages.values()}
    observations: dict[RelationKey, Observation] = {}
    # Telegram 的原生提及在入库时记录，整理时不能再计一次。
    if capture_mentions:
        for row in messages.values():
            for target in (mention_targets(row) & member_ids) - {row.user_id}:
                key = (row.user_id, target, RELATION_MENTION_TYPE)
                observations.setdefault(key, Observation()).timestamps[row.id] = (
                    row.received_at
                )

    if not isinstance(candidates, list):
        return observations
    for raw in candidates[:30]:
        try:
            item = _RelationCandidate.model_validate(raw)
        except ValidationError:
            continue
        subject, target = item.subject_user_id, item.object_user_id
        kind = normalize_relation_type(item.type)
        if (
            not kind
            or kind == RELATION_MENTION_TYPE
            or subject == target
            or target not in member_ids
        ):
            continue
        evidence = {
            mid: row.received_at
            for mid in item.evidence_message_ids
            if (row := messages.get(mid)) is not None
            and row.user_id == subject
            and (target in speakers or target in explicit_targets(row))
        }
        if not evidence:
            continue
        key = relation_pair_key(subject, target, kind)
        observation = observations.setdefault(key, Observation())
        observation.timestamps.update(evidence)
        note = sanitize_fact(item.note) or ""
        if item.confidence > observation.confidence or (
            item.confidence == observation.confidence and not observation.note
        ):
            observation.confidence = item.confidence
            observation.note = note
    return observations


def observe_mention(  # noqa: PLR0913
    group_id: int,
    pair: tuple[int, int],
    now: datetime,
    *,
    edge: AgentRelation | None,
    count: int = 1,
    receiver_bot_id: int = 0,
) -> AgentRelation:
    """提及按原生消息数统计，保留手工关系。"""
    if edge is None:
        return AgentRelation(
            group_id=group_id,
            receiver_bot_id=receiver_bot_id,
            subject_user_id=pair[0],
            object_user_id=pair[1],
            relation_type=RELATION_MENTION_TYPE,
            source_kind="mention",
            confidence=min(1.0, 0.55 + 0.02 * (count - 1)),
            evidence_count=count,
            last_seen_at=now,
        )
    if edge.source_kind not in ("manual", "agent"):
        edge.evidence_count += count
        edge.confidence = min(1.0, edge.confidence + 0.02 * count)
    edge.last_seen_at = max(edge.last_seen_at, now)
    return edge


def apply_observation(
    group_id: int,
    key: RelationKey,
    observation: Observation,
    *,
    edge: AgentRelation | None,
    receiver_bot_id: int = 0,
) -> AgentRelation:
    subject, target, kind = key
    seen = max(observation.timestamps.values())
    if kind == RELATION_MENTION_TYPE:
        return observe_mention(
            group_id,
            (subject, target),
            seen,
            edge=edge,
            count=len(observation.timestamps),
            receiver_bot_id=receiver_bot_id,
        )
    if edge is None:
        return AgentRelation(
            group_id=group_id,
            receiver_bot_id=receiver_bot_id,
            subject_user_id=subject,
            object_user_id=target,
            relation_type=kind,
            source_kind="auto",
            note=observation.note,
            confidence=observation.confidence,
            evidence_count=len(observation.timestamps),
            last_seen_at=seen,
        )

    edge.last_seen_at = max(edge.last_seen_at, seen)
    if edge.source_kind not in {"manual", "agent"}:
        previous = edge.confidence
        edge.evidence_count += len(observation.timestamps)
        edge.confidence = min(1.0, max(previous, observation.confidence) + 0.01)
        if observation.note and (
            not edge.note or observation.confidence >= previous + 0.15
        ):
            edge.note = observation.note
    return edge


async def store_group_relations(  # noqa: PLR0913
    session: Any,
    group_id: int,
    rows: list[GroupAgentMessage],
    candidates: object,
    *,
    member_ids: set[int],
    receiver_bot_id: int = 0,
) -> None:
    """只取本批命中的键和可能的镜像记录，不扫描全群关系。"""
    observations = collect_observations(
        rows, candidates, member_ids=member_ids, capture_mentions=receiver_bot_id == 0
    )
    if not observations:
        return
    edges = await existing_relations(
        session, group_id, receiver_bot_id, observations.keys()
    )
    for key, observation in observations.items():
        edge = edges.get(key)
        updated = apply_observation(
            group_id, key, observation, edge=edge, receiver_bot_id=receiver_bot_id
        )
        if edge is None:
            session.add(updated)
