# ruff: noqa: E501, C901, PLR0912
"""Telegram 群任务的目标解析、执行前复核和实际投递。"""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import get_session

from src.plugins.yawn_core.data_models.bot_group import BotGroup
from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.data_models.group_feature import GroupFeature
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.runtime.config_store import agent_runtime_enabled
from src.plugins.yawn_core.yawn_agent.schedule.execution import (
    RESULT_CREATOR_LEFT,
    RESULT_FAILED,
    RESULT_SILENT,
    RESULT_SKIPPED_DISABLED,
    RESULT_SPOKE,
    RESULT_UNKNOWN,
    RunOutcome,
    RunSnapshot,
    ScheduleRoute,
    wake_from_snapshot,
)
from src.plugins.yawn_core.yawn_agent.schedule.policy import (
    ScheduleSettings,
    load_settings,
)
from src.plugins.yawn_core.yawn_agent.schedule.store import (
    STATUS_ACTIVE,
    clip,
    get_task,
)
from src.plugins.yawn_core.yawn_agent.schedule.wake import (
    TELEGRAM_AGENT_SOURCE,
)

from .schedule_wake import (
    GROUP_ADMINS_TOOL,
    GROUP_INFO_TOOL,
    GROUP_MEMBERS_TOOL,
    GROUP_NOTICES_TOOL,
    NATIVE_READ_FINGERPRINT,
    NATIVE_READ_GRANT,
    TELEGRAM_GROUP_SCHEDULE_FILES,
    WEB_STATUS_TOOL,
    ScheduledFilePlan,
    TelegramWakeRoute,
    read_fingerprint,
    resolve_group_wake_route,
    scheduled_file_caption,
    scheduled_file_plan,
    scheduled_read_plan,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.agent_scheduled_task import (
        AgentScheduledTask,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import CurrentTurn


async def resolve(
    session: AsyncSession, group: BotGroup | None, task: AgentScheduledTask
) -> ScheduleRoute | None:
    if task.mode != "agent":
        return None
    route = await resolve_group_wake_route(
        session, group, task.bot_id, int(task.creator_user_id)
    )
    if route is None:
        return None
    schedule = task.schedule or {}
    return ScheduleRoute(
        partial(_run_telegram_agent, route),
        schedule.get(NATIVE_READ_GRANT),
        schedule.get(NATIVE_READ_FINGERPRINT),
    )


async def _telegram_wake_config(
    route: TelegramWakeRoute, snapshot: RunSnapshot,
) -> GroupAgentConfig | None:
    from .capture import _allowed_member

    if not route.is_current():
        return None
    group_id, actor = snapshot.group_id, snapshot.creator_user_id
    settings = load_settings()
    if (
        not settings.enabled or not settings.allow_agent_mode
        or not settings.group_open(group_id)
    ):
        return None
    async with get_session() as session:
        task = await get_task(session, snapshot.task_id, group_id=group_id)
        if (
            task is None or task.status != STATUS_ACTIVE
            or task.source_kind != TELEGRAM_AGENT_SOURCE
            or task.revision != snapshot.revision
            or task.lease_until is None or task.lease_until != snapshot.lease_until
            or task.lease_until <= now_beijing()
            or task.instruction != snapshot.instruction
            or snapshot.confirmed_read != (task.schedule or {}).get(NATIVE_READ_GRANT)
            or snapshot.confirmed_read_fingerprint
            != (task.schedule or {}).get(NATIVE_READ_FINGERPRINT)
            or task.mode != "agent"
            or task.creator_user_id != actor or task.bot_id != snapshot.bot_id
        ):
            return None
        group = await session.get(BotGroup, group_id)
        # Re-resolve the exact stored mapping before consuming this task.
        if await resolve_group_wake_route(session, group, task.bot_id, actor) != route:
            return None
        config = await session.get(GroupAgentConfig, group_id)
        feature = await session.get(GroupFeature, (group_id, "group_agent"))
        if (
            config is None or feature is None
            or not await agent_runtime_enabled(session, group_id, config=config)
            or not await _allowed_member(session, group_id, actor)
            or not await check_feature_permission(actor, group_id, "reminder", session)
        ):
            return None
        return config


async def _run_telegram_scheduled_file(
    route: TelegramWakeRoute, snapshot: RunSnapshot, settings: ScheduleSettings,
    plan: ScheduledFilePlan,
) -> RunOutcome:
    from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.group.dialogue import group_lock
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext

    from .media_computer_ports import run_group_file_kit
    from .member import current_group_member

    fingerprint = getattr(snapshot, "confirmed_read_fingerprint", None)
    if (
        snapshot.confirmed_read != plan.grant or snapshot.bot_id is None
        or (plan.readers and fingerprint is None)
        or (fingerprint is not None and fingerprint != read_fingerprint(snapshot.instruction))
    ):
        return RunOutcome(RESULT_SKIPPED_DISABLED)

    async def current() -> bool:
        if await _telegram_wake_config(route, snapshot) is None:
            return False
        member = await current_group_member(route.bot, route.chat_id, route.creator_id)
        return (
            member is not None and member.status in {"creator", "administrator"}
            and not member.user.is_bot and not getattr(member, "is_anonymous", False)
            and (not plan.readers or os.getenv(TELEGRAM_GROUP_SCHEDULE_FILES) == "1")
            and all(route.allows_read_tool(name, snapshot.group_id) for name in plan.readers)
        )

    async def run_bound() -> str:
        assert snapshot.bot_id is not None
        async with group_lock(snapshot.group_id, snapshot.bot_id):
            if not await current():
                return "disabled"
            context = ToolExecutionContext(
                route.bot, snapshot.group_id, snapshot.creator_user_id, None,
                BotGroupCapabilities(role="admin", can_manage=False, actions=frozenset()),
            )
            if plan.readers:
                try:
                    caption = await scheduled_file_caption(route, plan, context, current)
                except (PermissionError, ValueError, ToolError, KeyError, TypeError):
                    return "not_sent" if await current() else "disabled"
                if not caption or not await current():
                    return "disabled"
            else:
                caption = ""
            return await run_group_file_kit(
                route.bot, room=route.chat_id, actor=route.creator_id,
                bot_key=snapshot.bot_id, source=plan.source, context=context,
                current=current, caption=caption,
            )

    try:
        status = await asyncio.wait_for(run_bound(), timeout=settings.run_timeout_seconds)
    except (TelegramAdapterException, asyncio.TimeoutError):
        return RunOutcome(RESULT_UNKNOWN)
    if status == "sent":
        return RunOutcome(RESULT_SPOKE)
    if status == "unconfirmed":
        return RunOutcome(RESULT_UNKNOWN)
    if status == "disabled":
        return RunOutcome(RESULT_SKIPPED_DISABLED)
    return RunOutcome(RESULT_FAILED, error="本群定时文件任务未交付附件")


async def _run_telegram_agent(  # noqa: PLR0911, PLR0915 - scoped wake and delivery
    route: TelegramWakeRoute, snapshot: RunSnapshot, settings: ScheduleSettings,
) -> RunOutcome:
    from src.plugins.yawn_core.yawn_agent.group.native_text import (
        run_native_scheduled_group_text,
    )
    from src.plugins.yawn_core.yawn_agent.runtime.progress_notice import (
        strip_rhythm_markup,
    )
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolExecutionContext,
    )
    from src.plugins.yawn_core.yawn_agent.tools.handlers import web

    from .capabilities import TELEGRAM_TEXT
    from .context import telegram_group_text_context
    from .member import current_group_member
    from .member_list import scoped_member_list_binding
    from .notices import TelegramNotices
    from .reader import telegram_group_reader

    role_lost = False

    async def creator_is_admin() -> bool:
        nonlocal role_lost
        if role_lost:
            return False
        member = await current_group_member(route.bot, route.chat_id, route.creator_id)
        role_lost = not (
            member is not None and member.status in {"creator", "administrator"}
            and not member.user.is_bot and not getattr(member, "is_anonymous", False)
        )
        return not role_lost

    config = await _telegram_wake_config(route, snapshot)
    if config is None:
        return RunOutcome(RESULT_SKIPPED_DISABLED)
    member = await current_group_member(route.bot, route.chat_id, route.creator_id)
    if member is None:
        return RunOutcome(RESULT_CREATOR_LEFT)
    verified_admin = (
        member.status in {"creator", "administrator"} and not member.user.is_bot
        and not getattr(member, "is_anonymous", False)
    )
    if not verified_admin:
        return RunOutcome(RESULT_SKIPPED_DISABLED)

    if file_plan := scheduled_file_plan(snapshot.instruction):
        return await _run_telegram_scheduled_file(route, snapshot, settings, file_plan)

    plan = scheduled_read_plan(snapshot.instruction)
    if (
        (plan is None and snapshot.instruction.startswith("用["))
        or (plan.grant if plan else None) != snapshot.confirmed_read
        or (snapshot.confirmed_read_fingerprint is not None
            and snapshot.confirmed_read_fingerprint != read_fingerprint(snapshot.instruction))
        or (plan is not None and snapshot.confirmed_read_fingerprint is None
            and (WEB_STATUS_TOOL in plan.names or (plan.web_grants and len(plan.names) > 1)))
    ):
        return RunOutcome(RESULT_SKIPPED_DISABLED)
    read_names = plan.names if plan else frozenset()
    read_done: set[str] = set()
    read_issued: set[str] = set()
    sent: list[str] = []
    attempted = False
    used_history = False

    def tools_enabled() -> bool:
        return all(
            route.allows_read_tool(name, snapshot.group_id, actor_is_admin=verified_admin)
            for name in read_names
        )

    async def allowed() -> bool:
        return not role_lost and await _telegram_wake_config(route, snapshot) is not None and (
            not used_history or route.allows_history()
        ) and tools_enabled()

    async def allow_read() -> bool:
        return await allowed() and await creator_is_admin() and tools_enabled()

    async def claim_read(name: str) -> None:
        if not await allow_read() or name in read_issued:
            raise PermissionError("未获准在本次定时任务重复调用该工具")
        read_issued.add(name)

    reader = None
    if plan:
        native = telegram_group_reader(
            route.bot, route.chat_id, snapshot.group_id, allow_read,
            session_factory=get_session,
            admin_list_requested=GROUP_ADMINS_TOOL in read_names,
        )

        async def read_group_info() -> dict[str, Any]:
            await claim_read(GROUP_INFO_TOOL)
            result = await native.group_info()
            read_done.add(GROUP_INFO_TOOL)
            return result

        async def read_group_admins() -> list[dict[str, Any]]:
            if native.group_admins is None:
                raise PermissionError("本群没有授权查询管理员")
            await claim_read(GROUP_ADMINS_TOOL)
            result = await native.group_admins()
            read_done.add(GROUP_ADMINS_TOOL)
            return result

        async def read_public(
            name: str, field: str, value: str, args: dict[str, Any], ctx: ToolExecutionContext,
        ) -> Any:
            if args != {field: value}:
                raise PermissionError("只会读取任务中由管理员确认的固定目标一次")
            await claim_read(name)
            # claim_read verified the live non-anonymous Telegram creator.
            # Only this handler sees the role, never the model or other tools.
            result = await web.handle(
                name, args, replace(ctx, actor_can_manage=verified_admin), before_call=allow_read
            )
            read_done.add(name)
            return result

        bindings: dict[str, NativeToolBinding] = {}

        def record_read(name: str, binding: NativeToolBinding) -> NativeToolBinding:
            async def read_bound(args: dict[str, Any], ctx: ToolExecutionContext) -> Any:
                if args:
                    raise PermissionError("定时同群只读工具不接受额外目标")
                await claim_read(name)
                result = await binding.execute(args, ctx)
                read_done.add(name)
                return result

            return replace(binding, execute=read_bound, fields=frozenset())

        if GROUP_MEMBERS_TOOL in read_names:
            roster = await scoped_member_list_binding(
                bot=route.bot, room=route.chat_id, actor=route.creator_id,
                group_id=snapshot.group_id, user_id=snapshot.creator_user_id,
                allowed=allow_read, session_factory=get_session,
            )
            if roster is None:
                return RunOutcome(RESULT_SKIPPED_DISABLED)
            bindings[GROUP_MEMBERS_TOOL] = record_read(GROUP_MEMBERS_TOOL, roster)
        if GROUP_NOTICES_TOOL in read_names:
            notices = TelegramNotices(
                route.bot, route.adapter, route.chat_id, snapshot.group_id,
                after=0, allowed=allow_read,
            )
            bindings[GROUP_NOTICES_TOOL] = record_read(
                GROUP_NOTICES_TOOL, NativeToolBinding(allow_read, notices.read_tool)
            )
        if WEB_STATUS_TOOL in read_names:
            from .business_tools import telegram_web_status

            async def read_status(args: dict[str, Any], ctx: ToolExecutionContext) -> Any:
                result = await web.handle(WEB_STATUS_TOOL, args, ctx)
                if not await allow_read():
                    raise PermissionError("本群搜索状态查询已撤权")
                return telegram_web_status(result)

            bindings[WEB_STATUS_TOOL] = record_read(
                WEB_STATUS_TOOL, NativeToolBinding(allow_read, read_status),
            )
        for name, field, value in plan.web_grants:
            bindings[name] = NativeToolBinding(
                allow_read, partial(read_public, name, field, value),
                fields=frozenset({field}), options={field: (value,)},
            )
        reader = replace(
            native, group_info=read_group_info,
            group_admins=read_group_admins if GROUP_ADMINS_TOOL in read_names else None,
            basic_read_tools=read_names & {GROUP_INFO_TOOL},
            basic_reads=bool(read_names & {GROUP_INFO_TOOL, GROUP_ADMINS_TOOL}),
            discover_bindings=False, bindings=bindings,
        )

    async def load_context(model: str, current: CurrentTurn) -> dict[str, Any]:
        nonlocal used_history
        empty = {"group": {"name": "Telegram"}}
        if not route.allows_history():
            return empty
        if not await creator_is_admin() or not await allowed() or not route.allows_history():
            return empty
        async with get_session() as session:
            context = await telegram_group_text_context(
                session, snapshot.group_id, int(snapshot.bot_id or 0), current, model=model
            )
        if not route.allows_history():
            return empty
        used_history = bool(context.get("messages"))
        return context

    async def before_delivery() -> bool:
        nonlocal attempted
        if not await creator_is_admin() or not await allowed():
            return False
        attempted = True
        return True

    async def send(text: str) -> None:
        body = strip_rhythm_markup(text).strip()[:4000]
        if not body or not read_names <= read_done:
            return
        receipt = await route.adapter.send_guarded_group_agent_text(
            route.bot, chat_id=route.chat_id, text=body,
            before_attempt=before_delivery, verify_sent_text=True,
        )
        if receipt is not None:
            sent.append(body)

    try:
        await asyncio.wait_for(
            run_native_scheduled_group_text(
                config, wake_from_snapshot(snapshot), snapshot.instruction,
                platform=TELEGRAM_TEXT,
                bot_id=int(snapshot.bot_id or 0), allowed=allowed, send=send,
                load_context=load_context, group_reader=reader,
            ),
            timeout=settings.run_timeout_seconds,
        )
    except (TelegramAdapterException, asyncio.TimeoutError):
        if attempted:
            # The network may already have accepted the message: do not retry it.
            return RunOutcome(RESULT_UNKNOWN)
        raise
    except TelegramOutboundAuthorizationError:
        return RunOutcome(RESULT_SKIPPED_DISABLED)
    if sent:
        # History and scoped lookup output belong in the Telegram room only.
        no_receipt_text = used_history or bool(read_names - {GROUP_INFO_TOOL})
        preview = "" if no_receipt_text else clip(" / ".join(sent), 300)
        return RunOutcome(RESULT_SPOKE, preview=preview)
    if attempted:
        return RunOutcome(RESULT_UNKNOWN)
    if not await allowed():
        return RunOutcome(RESULT_SKIPPED_DISABLED)
    if not read_names <= read_done:
        return RunOutcome(RESULT_FAILED, error="未成功执行已授权的定时查询")
    return RunOutcome(RESULT_SILENT)
