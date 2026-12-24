# ruff: noqa: TID252, TRY003, E501
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from src.plugins.yawn_core.data_models.agent_memory import AgentMemory, AgentPrivacy
from src.plugins.yawn_core.data_models.user_group import UserGroup

from ...context.models import now_beijing
from ...group.insights.tools import list_user_relations, record_user_relation
from ...memory.access import record_access
from ...memory.bot_bond import (
    bond_moments,
    bond_summary,
    forget_member_bond,
    note_member_bond,
    prefetch_bonds,
)
from ...memory.retrieval import (
    evidence_images,
    opted_out_user_ids,
    search_group_memories,
)
from ...memory.scope import SCOPED_GROUP_VISIBILITY, TelegramMemoryReceiver
from ...memory.self_service import forget_member_facts, remember_member_fact
from ...runtime.log import dbg
from ..execution import ToolExecutionContext, ToolHandlerResult
from ..support import (
    DEFAULT_MEMORY_TOOL_LIMIT,
    DEFAULT_PROFILE_TOOL_LIMIT,
    MAX_MEMORY_TOOL_LIMIT,
    MAX_PROFILE_TOOL_LIMIT,
    _tool_result_limit,
)

FAMILY = "memory"
NAMES = frozenset(
    [
        "get_person_profile",
        "search_group_memory",
        "list_user_relations",
        "record_user_relation",
        "remember_about_me",
        "forget_about_me",
        "get_my_relationship",
        "note_our_bond",
    ]
)
_WRITE_TOOLS = frozenset(
    {"record_user_relation", "remember_about_me", "forget_about_me", "note_our_bond"}
)
# 关系查询工具一次返回的共同经历条数。
_BOND_TOOL_MOMENTS = 5
_PROFILE_TYPE_ORDER = {"core": 0, "profile": 1}


async def _shared_profile_items(
    session: Any, group_id: int, subject_id: int, existing_keys: set[str], *, now: Any
) -> list[dict[str, Any]]:
    """他本人允许群里也知道的私聊事实（memory_link）；本群已有同类别画像的不重复给。"""

    from ...memory import link as memory_link

    try:
        shared = await memory_link.shared_facts_for_group(
            session, group_id, [subject_id], now=now
        )
    except Exception:  # noqa: BLE001
        return []
    items: list[dict[str, Any]] = []
    for row in shared.get(subject_id, []):
        if str(row.memory_key) in existing_keys:
            continue
        view = memory_link.shared_view(row)
        if view is not None:
            items.append(
                {
                    "key": view["key"],
                    "content": view["content"],
                    "confidence": view["confidence"],
                    "core": False,
                    "self_reported": True,
                    "shared_by_member": True,
                    "last_confirmed": (row.updated_at or now).date().isoformat(),
                }
            )
    return items


async def _mirror_self_fact(  # noqa: PLR0913
    session: Any, group_id: int, user_id: int, key: str, content: str, *, now: Any
) -> None:
    """群里亲口让我记住的关于他自己的事，私聊里也记着（单向：群 → 私聊，memory_link）。

    同时解除这件事的“忘掉”记录（他又亲口说了）。失败不影响群里的结果。
    """

    from ...memory import link as memory_link
    from ...private import memory as private_memory

    if not memory_link.enabled():
        return
    memory_link.clear_tombstones_for(
        user_id, key, content, now=now, everywhere=True, group_id=group_id
    )
    if not memory_link.group_self_facts_enabled():
        return
    try:
        async with session.begin_nested():
            mirrored = await private_memory.remember(
                session, user_id, key, content, now=now, source="agent"
            )
    except Exception:  # noqa: BLE001
        dbg(f"群 {group_id} remember_about_me: 私聊侧没记上（成员 {user_id} key={key}）")
        return
    if mirrored.get("created") or mirrored.get("changed"):
        memory_link.log_event(user_id, "group_self_fact", now=now, key=key)


async def _forget_linked(  # noqa: PLR0913
    session: Any,
    group_id: int,
    user_id: int,
    *,
    key: str | None,
    keyword: str | None,
    everywhere: bool,
    now: Any,
) -> dict[str, Any]:
    """群里的“忘掉”：记墓碑挡住整理再学回来；everywhere 时连他别的群和私聊记忆一起删。

    返回给群里的结果只说“别处也清了”，不报他在哪些群、私聊里记过什么。
    """

    from ...memory import link as memory_link
    from ...private import memory as private_memory

    if not memory_link.enabled():
        return {}
    extra: dict[str, Any] = {}
    elsewhere = False
    if everywhere:
        others = (
            await session.execute(
                select(UserGroup.group_id).where(
                    UserGroup.user_id == user_id,
                    UserGroup.is_active.is_(True),
                    UserGroup.group_id != group_id,
                )
            )
        ).scalars().all()
        for other in others:
            privacy = await session.get(AgentPrivacy, (int(other), user_id))
            if privacy is not None and privacy.opted_out:
                continue
            outcome = await forget_member_facts(
                session, int(other), user_id, raw_key=key, keyword=keyword
            )
            elsewhere = elsewhere or bool(outcome.get("changed"))
        try:
            private = await private_memory.forget(session, user_id, key=key, keyword=keyword)
            elsewhere = elsewhere or bool(private.get("changed"))
        except ValueError:
            pass
        extra["everywhere"] = True
        extra["cleared_elsewhere"] = elsewhere
    tombstone = memory_link.add_tombstone(
        user_id,
        key=key,
        keyword=keyword,
        scope="everywhere" if everywhere else "group",
        group_id=group_id,
        now=now,
        kind="group_forget_everywhere" if everywhere else "forget",
    )
    if tombstone:
        extra["wont_relearn"] = True
    return extra


async def handle(  # noqa: C901, PLR0912, PLR0915
    name: str, args: dict[str, Any], context: ToolExecutionContext,
    *, receiver: TelegramMemoryReceiver | None = None,
) -> ToolHandlerResult:
    group_id = context.group_id
    session = context.session
    now = now_beijing()
    if name == "get_person_profile":
        subject_id = int(args["user_id"])
        limit = _tool_result_limit(
            args, default=DEFAULT_PROFILE_TOOL_LIMIT, maximum=MAX_PROFILE_TOOL_LIMIT
        )
        privacy = (
            await session.get(AgentPrivacy, (group_id, subject_id))
            if session is not None
            else None
        )
        # 隐私退出在读路径同样生效：不得再输出其画像。
        rows: list[Any] = []
        if privacy is not None and privacy.opted_out:
            dbg(
                f"群 {group_id} get_person_profile: 用户 {subject_id} "
                "已隐私退出,返回空画像"
            )
        if privacy is None or not privacy.opted_out:
            # 旧实现无 ORDER BY：画像超过 limit 时返回的是数据库任意子集，
            # 称呼这类核心事实可能被挤掉。这里核心优先、再按置信度与新鲜度。
            stmt = (
                select(AgentMemory)
                .where(
                    AgentMemory.group_id == group_id,
                    AgentMemory.subject_user_id == subject_id,
                    AgentMemory.memory_type.in_(("core", "profile")),
                    *(
                        (AgentMemory.scope == receiver.memory_scope,
                         AgentMemory.visibility == SCOPED_GROUP_VISIBILITY,
                         AgentMemory.related_user_ids == [subject_id])
                        if receiver else (AgentMemory.visibility.in_(("group", "public")),)
                    ),
                    (
                        AgentMemory.expires_at.is_(None)
                        | (AgentMemory.expires_at >= now)
                    ),
                )
                .order_by(
                    AgentMemory.confidence.desc(),
                    AgentMemory.updated_at.desc(),
                    AgentMemory.id.desc(),
                )
                .limit(30)
            )
            rows = (
                list((await session.execute(stmt)).scalars().all())
                if session is not None
                else []
            )
            rows.sort(
                key=lambda row: _PROFILE_TYPE_ORDER.get(str(row.memory_type), 2)
            )
            rows = rows[:limit]
            record_access((int(row.id or 0) for row in rows), now=now)
        result = [
            {
                "key": row.memory_key,
                "content": str(row.content or "")[:600],
                "confidence": round(float(row.confidence or 0.0), 3),
                "core": row.memory_type == "core",
                "self_reported": row.source_kind == "agent",
                "last_confirmed": (row.updated_at or now).date().isoformat(),
            }
            for row in rows
        ]
        if receiver is None and session is not None and (privacy is None or not privacy.opted_out):
            result.extend(
                await _shared_profile_items(
                    session, group_id, subject_id, {str(item["key"]) for item in result}, now=now
                )
            )
    elif name == "search_group_memory":
        query = str(args.get("query", "")).strip()
        if not query:
            raise ValueError("query 不能为空")
        limit = _tool_result_limit(
            args, default=DEFAULT_MEMORY_TOOL_LIMIT, maximum=MAX_MEMORY_TOOL_LIMIT
        )
        reader = context.native_group_reader
        if reader is not None:
            if reader.search_memory is None:
                raise PermissionError("当前群未开放记忆查询")
            rows = await reader.search_memory(query, limit)
            images = {}
        else:
            rows = (
                await search_group_memories(
                    session, group_id, query, limit=limit, now=now
                )
                if session is not None
                else []
            )
            images = (
                await evidence_images(session, group_id, rows)
                if session is not None
                else {}
            )
        result = []
        for row in rows:
            item: dict[str, Any] = {
                "type": row.memory_type,
                "key": row.memory_key,
                "content": str(row.content or "")[:600],
                "confidence": round(float(row.confidence or 0.0), 3),
                "date": (row.updated_at or now).date().isoformat(),
            }
            if int(row.subject_user_id or 0):
                item["subject_user_id"] = int(row.subject_user_id)
            media_refs = images.get(int(row.id or 0), [])
            if media_refs:
                item["media_types"] = ["image"] * len(media_refs)
                item["_agent_media_refs"] = media_refs[:8]
            result.append(item)
        dbg(
            f"群 {group_id} search_group_memory: query={query!r} "
            f"返回 {len(result)} 条"
        )
    elif name == "list_user_relations":
        result = await list_user_relations(
            context, args, now=now, receiver_bot_id=receiver.bot_id if receiver else 0
        )
    elif name == "record_user_relation":
        result = await record_user_relation(
            context, args, now=now, receiver_bot_id=receiver.bot_id if receiver else 0
        )
    elif name == "remember_about_me":
        if session is None:
            raise PermissionError("记忆写入需要数据库会话")
        if context.actor_user_id is None:
            raise PermissionError("记忆写入需要明确的调用者")
        # 只传这次自述。群里合并后的旧列表可能包含私聊已经忘掉的内容。
        content = str(args.get("content") or "")
        result = await remember_member_fact(
            session,
            group_id,
            int(context.actor_user_id),
            str(args.get("key") or ""),
            content,
            now=now,
            receiver=receiver,
        )
        if receiver is None:
            await _mirror_self_fact(
                session, group_id, int(context.actor_user_id), result["key"], content, now=now
            )
        else:
            from ...memory.filters import update_filter

            await update_filter(
                session, receiver, int(context.actor_user_id), now=now,
                key=result["key"], remember=content,
            )
        dbg(
            f"群 {group_id} remember_about_me: 成员 {context.actor_user_id} "
            f"key={result['key']} created={result['created']}"
        )
    elif name == "get_my_relationship":
        if session is None:
            raise PermissionError("关系查询需要数据库会话")
        raw_target = args.get("user_id")
        subject_id = (
            int(raw_target)
            if raw_target is not None
            else int(context.actor_user_id or 0)
        )
        if subject_id == 0 or (receiver is None and subject_id < 0):
            raise ValueError("需要 user_id 或明确的调用者")
        bot_id = receiver.bot_id if receiver else int(getattr(context.bot, "self_id", 0) or 0)
        opted_out = await opted_out_user_ids(session, group_id)
        bonds = (
            None
            if subject_id in opted_out
            else await prefetch_bonds(session, group_id, user_ids={subject_id}, bot_id=bot_id)
        )
        bond = (bonds or {}).get((bot_id, subject_id))
        if bond is None:
            result = {"user_id": subject_id, "known": False}
        else:
            summary = bond_summary(bond, now)
            moment_rows = await bond_moments(
                session, group_id, subject_id, bot_id, receiver=receiver,
                now=now, limit=_BOND_TOOL_MOMENTS,
            )
            record_access((int(row.id or 0) for row in moment_rows), now=now)
            result = {
                "known": True,
                **{
                    key: value
                    for key, value in summary.items()
                    if key != "bot_id" and value not in ("", [], None)
                },
                "shared_moments": [
                    {
                        "content": str(row.content or ""),
                        "date": (row.updated_at or now).date().isoformat(),
                    }
                    for row in moment_rows
                ],
            }
        dbg(
            f"群 {group_id} get_my_relationship: 成员 {subject_id} "
            f"known={result.get('known')}"
        )
    elif name == "note_our_bond":
        if session is None:
            raise PermissionError("关系写入需要数据库会话")
        if context.actor_user_id is None:
            raise PermissionError("关系写入需要明确的调用者")
        actor_id = int(context.actor_user_id)
        if actor_id in await opted_out_user_ids(session, group_id):
            raise PermissionError("该成员已退出 Agent 记忆，不能写入")
        result = await note_member_bond(
            session,
            group_id=group_id,
            bot_id=receiver.bot_id if receiver else int(getattr(context.bot, "self_id", 0) or 0),
            user_id=actor_id,
            kind=str(args.get("kind") or ""),
            content=str(args.get("content") or ""),
            now=now,
            receiver=receiver,
        )
        dbg(
            f"群 {group_id} note_our_bond: 成员 {actor_id} kind={result['kind']} "
            f"created={result['created']}"
        )
    elif name == "forget_about_me" and str(args.get("key") or "") == "bot_bond":
        if session is None:
            raise PermissionError("记忆删除需要数据库会话")
        if context.actor_user_id is None:
            raise PermissionError("记忆删除需要明确的调用者")
        forgotten = await forget_member_bond(
            session, group_id=group_id, user_id=int(context.actor_user_id),
            receiver=receiver, bot_id=int(getattr(context.bot, "self_id", 0) or 0),
        )
        from ...memory.bot_bond import forget_group_moments

        forgotten["moments"] += await forget_group_moments(
            session, group_id, int(context.actor_user_id)
        )
        result = {
            "removed": (
                ["bot_bond"] if forgotten["removed"] or forgotten["moments"] else []
            ),
            "trimmed": [],
            **({"protected": ["bot_bond"]} if forgotten["protected"] else {}),
        }
        dbg(
            f"群 {group_id} forget_about_me(bot_bond): 成员 {context.actor_user_id} "
            f"结果 {forgotten}"
        )
    elif name == "forget_about_me":
        if session is None:
            raise PermissionError("记忆删除需要数据库会话")
        if context.actor_user_id is None:
            raise PermissionError("记忆删除需要明确的调用者")
        result = await forget_member_facts(
            session,
            group_id,
            int(context.actor_user_id),
            raw_key=str(args.get("key") or "") or None,
            keyword=str(args.get("keyword") or "") or None,
            receiver=receiver,
        )
        if receiver is not None:
            from ...memory.filters import update_filter

            if await update_filter(
                session, receiver, int(context.actor_user_id), now=now,
                key=args.get("key"), keyword=args.get("keyword"),
            ):
                result["wont_relearn"] = True
            return ToolHandlerResult(result, mutated_db=True, needs_commit=True)
        result.update(
            await _forget_linked(
                session,
                group_id,
                int(context.actor_user_id),
                key=str(args.get("key") or "") or None,
                keyword=str(args.get("keyword") or "") or None,
                everywhere=bool(args.get("everywhere")),
                now=now,
            )
        )
        if not args.get("key") and not args.get("keyword"):
            # “把我忘掉”不带范围时，连同他和 Bot 之间的关系一起忘掉。
            forgotten = await forget_member_bond(
                session, group_id=group_id, user_id=int(context.actor_user_id)
            )
            if forgotten["removed"] or forgotten["moments"]:
                result["removed"] = [*result["removed"], "bot_bond"]
        dbg(
            f"群 {group_id} forget_about_me: 成员 {context.actor_user_id} "
            f"removed={result['removed']} trimmed={result['trimmed']}"
        )
    else:
        raise ValueError(f"{FAMILY} handler 不支持工具: {name}")
    mutated = name in _WRITE_TOOLS
    return ToolHandlerResult(result, mutated_db=mutated, needs_commit=mutated)
