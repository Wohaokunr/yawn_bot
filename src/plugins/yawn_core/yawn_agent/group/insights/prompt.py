"""把可见的群内关系投影到群聊与私聊的发言人资料。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.yawn_agent.memory.hygiene import sanitize_fact

from .relations import SYMMETRIC_RELATION_TYPES, ranked_relations

if TYPE_CHECKING:
    from datetime import datetime


def relation_lines(
    rows: list[Any], names: dict[int, str], *, now: datetime
) -> list[str]:
    """群聊统一按衰减后的置信度、证据量排序；无方向的关系只保留一条。"""

    def label(uid: int) -> str:
        return f"{names[uid]}({uid})" if names.get(uid) else str(uid)

    result = []
    for row in ranked_relations(rows, now, limit=20):
        kind = row.relation_type
        end = "—" if kind in SYMMETRIC_RELATION_TYPES else "→"
        pair = f"{label(row.subject_user_id)} —{kind}{end} {label(row.object_user_id)}"
        note = sanitize_fact(row.note) or ""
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
