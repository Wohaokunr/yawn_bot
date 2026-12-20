"""同一批群内事实的两种阅读顺序：先看我在群里的位置，再按人看事实与来往。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.exc import OperationalError, ProgrammingError

from src.plugins.yawn_core.data_models.agent_bot_bond import AgentBotBond
from src.plugins.yawn_core.data_models.agent_memory import AgentPrivacy
from src.plugins.yawn_core.data_models.user_group import UserGroup

from .bot_bond import bond_table_missing

_RECENT_DAYS = 14
_CIRCLE_SIZE = 3


def _position(
    callers: int, recipients: int, partners: int, regulars: int, recent: int
) -> str:
    """只陈述有结构证据的往来，不推断情绪、管理权或群友意愿。"""
    if regulars >= _CIRCLE_SIZE:
        place = "我和好几位群友在不同日子都有来往，也聊过好几个来回"
    elif regulars:
        place = "我和一小圈群友有持续来往，彼此接过话"
    elif partners:
        place = "我和群友已有一来一回的交流，还看不出固定的相处方式"
    elif callers and recipients:
        place = "群友找过我，我也向群友搭过话，还没有明确的来回交流"
    elif callers:
        place = "有人主动找过我，还没有明确的接话记录"
    elif recipients:
        place = "我向群友搭过话，还没见到明确的回应"
    else:
        return ""
    if not recent:
        return f"{place}。这两周没看到新的直接互动"
    return place


async def group_positions(
    session: Any,
    group_ids: set[int],
    *,
    now: datetime,
    bot_id: int | None = None,
    allowed_members: set[int] | None = None,
) -> dict[tuple[int, int], str]:
    """一次聚合，不复制成员资料。Telegram 只在实时核验过的成员范围内计算。"""
    if not group_ids or (allowed_members is not None and not allowed_members):
        return {}
    if allowed_members is None and any(gid < 0 for gid in group_ids):
        return {}
    bond = AgentBotBond
    known = bond.member_to_bot_count > 0
    replied = bond.bot_to_member_count > 0
    exchanged = bond.exchange_count > 0
    present = (
        ~select(AgentPrivacy.user_id)
        .where(
            AgentPrivacy.group_id == bond.group_id,
            AgentPrivacy.user_id == bond.user_id,
            AgentPrivacy.opted_out.is_(True),
        )
        .exists()
    )
    active = (
        ~select(UserGroup.user_id)
        .where(
            UserGroup.group_id == bond.group_id,
            UserGroup.user_id == bond.user_id,
            UserGroup.is_active.is_(False),
        )
        .exists()
    )

    def count(condition: Any) -> Any:
        return func.sum(case((condition, 1), else_=0))

    query = select(
        bond.group_id,
        bond.bot_id,
        count(known),
        count(replied),
        count(exchanged),
        count(exchanged & (bond.active_days > 1)),
        count(bond.last_interaction_at >= now - timedelta(days=_RECENT_DAYS)),
    ).where(
        bond.group_id.in_(group_ids),
        bond.user_id != bond.bot_id,
        known | replied | exchanged,
        present,
        active,
    )
    if bot_id is not None:
        query = query.where(bond.bot_id == bot_id)
    if allowed_members is not None:
        query = query.where(bond.user_id.in_(allowed_members))
    try:
        rows = await session.execute(query.group_by(bond.group_id, bond.bot_id))
    except (OperationalError, ProgrammingError) as error:
        if bond_table_missing(error):
            return {}
        raise
    return {(group, bot): _position(*counts) for group, bot, *counts in rows}


def relation_lines(
    rows: list[Any], names: dict[int, str], *, now: datetime
) -> list[str]:
    """群聊统一按衰减后的置信度、证据量排序；无方向的关系只保留一条。"""
    from .memory import dedupe_symmetric_relations, effective_relation_confidence

    def label(uid: int) -> str:
        return f"{names[uid]}({uid})" if names.get(uid) else str(uid)

    def priority(row: Any) -> tuple[float, int, int]:
        confidence = effective_relation_confidence(
            float(row.confidence or 0), row.last_seen_at, now
        )
        return -confidence, -int(row.evidence_count or 0), int(row.id or 0)

    result = []
    for row in dedupe_symmetric_relations(sorted(rows, key=priority))[:20]:
        pair = (
            f"{label(row.subject_user_id)} —{row.relation_type}→ "
            f"{label(row.object_user_id)}"
        )
        note = str(row.note or "").strip()
        result.append(f"{pair}：{note}" if note else pair)
    return result


def speaker_view(speaker: dict[str, Any]) -> dict[str, Any]:
    """每人只出现一次。主题、群友之间的关系和没有主体的资料保持原有归属。"""
    people: dict[str, dict[str, Any]] = {}

    def member(uid: Any, name: Any) -> dict[str, Any]:
        person = people.setdefault(str(uid), {"user_id": uid})
        if name and not person.get("name"):
            person["name"] = name
        return person

    for entry in speaker.get("members", []):
        member(entry.get("user_id"), entry.get("name")).update(entry)
    unassigned = []
    for item in speaker.get("memories", []):
        uid = item.get("subject_user_id")
        if not uid:
            unassigned.append(item)
            continue
        person = member(uid, item.get("subject_name"))
        if item.get("source_scope") == "speaker":
            person["speaker"] = True
        fact = {
            key: value
            for key, value in item.items()
            if key not in {"subject_user_id", "subject_name", "source_scope"}
        }
        person.setdefault("facts", []).append(fact)
    for bond in speaker.get("bot_bonds", []):
        person = member(bond["user_id"], bond.get("name"))
        person["bot_bonds"] = {
            key: value for key, value in bond.items() if key not in {"user_id", "name"}
        }
    view = {
        key: value
        for key, value in speaker.items()
        if key not in {"members", "memories", "bot_bonds"}
    }
    if people:
        view["members"] = list(people.values())
    if unassigned:
        view["memories"] = unassigned
    return view


def private_view(stable: dict[str, Any]) -> dict[str, Any]:
    """私聊先认人，再按共同群放回当时的称呼、关系和话题。群名在读取时已消歧。"""
    view: dict[str, Any] = {}
    user = dict(stable.get("user", {}))
    if relationship := stable.get("relationship"):
        user["bot_bonds"] = relationship
    facts = [*stable.get("told_you_in_private", []), *stable.get("group_profile", [])]
    if facts:
        user["facts"] = facts
    if user:
        view["user"] = user

    groups = _private_groups(stable)
    if groups:
        view["groups"] = groups
    for key in ("memory_conflicts", "memory_rules"):
        if key in stable:
            view[key] = stable[key]
    return view


def _private_groups(stable: dict[str, Any]) -> list[dict[str, Any]]:
    groups = {name: {"name": name} for name in stable.get("groups", [])}

    def split(entry: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        item = dict(entry)
        name = item.pop("group")
        return groups.setdefault(name, {"name": name}), item

    for entry in stable.get("names_in_groups", []):
        group, card = split(entry)
        group.update(card)
    for entry in stable.get("bonds_in_groups", []):
        group, bond = split(entry)
        if place := bond.pop("my_place", None):
            group["my_place"] = place
        if bond:
            group["bot_bonds"] = bond
    for entry in stable.get("people_you_both_know", []):
        group, peer = split(entry)
        group.setdefault("people_you_both_know", []).append(peer)
    for entry in stable.get("group_happenings", []):
        group, happening = split(entry)
        group["group_happenings"] = happening
    return [groups[name] for name in sorted(groups)]
