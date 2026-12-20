"""Explicit, default-off service bootstrap for the Telegram text pilot."""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from nonebot_plugin_orm import get_session

from src.plugins.yawn_core import llm

from .private_tools import TOOLS_BY_NAME, available_tools
from .telegram_private_pilot_gate import (
    TelegramPrivatePilotEnrollment,
    TelegramPrivatePilotSettings,
)
from .telegram_private_text_pilot import build_telegram_private_text_pilot

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from nonebot.matcher import Matcher
    from openai.types.chat import (
        ChatCompletionMessage,
        ChatCompletionMessageParam,
        ChatCompletionToolParam,
    )

    from .telegram_private_text_pilot import TelegramPrivateTextPilot
    from .telegram_private_text_turn import TelegramCompletion


_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT"
_ENROLLMENT = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
_MEDIA = "YAWN_TELEGRAM_PRIVATE_PILOT_MEDIA"
_DOCUMENTS = "YAWN_TELEGRAM_PRIVATE_PILOT_DOCUMENTS"
_VISION = "YAWN_TELEGRAM_PRIVATE_PILOT_VISION"
_OUTBOUND = "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND"
_SANDBOX_INBOX = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_INBOX"
_SANDBOX_TOOLS = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS"
_SANDBOX_EXECUTION = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_EXECUTION"
_STICKER_INTAKE = "YAWN_TELEGRAM_PRIVATE_STICKER_INTAKE"
_AGENDA_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT"
_PROFILE_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_PROFILE_ROOT"
_MEMORY_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_MEMORY_ROOT"
_TASKS = "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS"
_TASKS_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS_ROOT"
_WEB_DAILY = "YAWN_TELEGRAM_PRIVATE_PILOT_WEB_DAILY"
_MAX_ENROLLMENT_CHARS = 4096
_ROW = re.compile(r"([1-9][0-9]{0,15}):([1-9][0-9]{0,15}):(-?[1-9][0-9]{0,18})")


def _settings(environ: Mapping[str, str]) -> TelegramPrivatePilotSettings:
    raw = environ.get(_ENROLLMENT, "")
    if environ.get(_FLAG) != "1" or not raw or len(raw) > _MAX_ENROLLMENT_CHARS:
        return TelegramPrivatePilotSettings()
    entries: set[TelegramPrivatePilotEnrollment] = set()
    for row in raw.split(","):
        if (match := _ROW.fullmatch(row)) is None:
            return TelegramPrivatePilotSettings()
        bot_id, user_id, storage_id = match.groups()
        try:
            entry = TelegramPrivatePilotEnrollment(bot_id, user_id, int(storage_id))
        except ValueError:
            return TelegramPrivatePilotSettings()
        if entry in entries:
            return TelegramPrivatePilotSettings()
        entries.add(entry)
    return replace(
        TelegramPrivatePilotSettings.from_enrollment(
            frozenset(entries), pilot_enabled=True
        ),
        media_enabled=environ.get(_MEDIA) == "1",
        documents_enabled=environ.get(_DOCUMENTS) == "1",
        vision_enabled=environ.get(_VISION) == "1",
        outbound_enabled=environ.get(_OUTBOUND) == "1",
        auto_sticker_enabled=environ.get("YAWN_TELEGRAM_PRIVATE_AUTO_STICKER") == "1",
        sandbox_inbox_enabled=environ.get(_SANDBOX_INBOX) == "1",
        sandbox_tools_enabled=environ.get(_SANDBOX_TOOLS) == "1",
        sandbox_execution_enabled=environ.get(_SANDBOX_EXECUTION) == "1",
        sticker_intake_enabled=environ.get(_STICKER_INTAKE) == "1",
    )


def _configured_private_root(environ: Mapping[str, str], key: str) -> Path | None:
    raw = environ.get(key)
    if not raw:
        return None
    path = Path(raw)
    try:
        if path.is_absolute() and path.resolve(strict=True) == path and path.is_dir():
            return path
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def memory_enrolled(bot_id: int, native_id: str, user_id: int) -> bool:
    """跨端召回同样检查当前 Bot 的开关、存储配置和精确的三元组。"""
    settings = _settings(os.environ)
    return bool(
        settings.active
        and settings.enrollment
        and _configured_private_root(os.environ, _MEMORY_ROOT)
        and any(
            (entry.bot_id, entry.user_id, entry.storage_user_id)
            == (str(bot_id), native_id, user_id)
            for entry in settings.enrollment
        )
    )


async def _complete(
    messages: list[ChatCompletionMessageParam],
    tools: list[ChatCompletionToolParam],
    *,
    tool_choice: str,
) -> ChatCompletionMessage | None:
    result = await llm.complete_with_tools_result(
        messages,
        tools,
        task="agent_dialogue",
        max_tokens=llm.NO_OUTPUT_LIMIT,
        tool_choice=tool_choice,
        observe_payload=False,
    )
    if result.message is not None:
        return result.message
    if result.error_kind == "timeout":
        raise asyncio.TimeoutError
    if result.error_kind == "empty":
        return None
    msg = "Telegram private Agent model is unavailable"
    raise OSError(msg)


def telegram_private_agenda_root(environ: Mapping[str, str]) -> Path | None:
    return _configured_private_root(environ, _AGENDA_ROOT)


def telegram_private_profile_root(environ: Mapping[str, str]) -> Path | None:
    return _configured_private_root(environ, _PROFILE_ROOT)


def telegram_private_task_root(environ: Mapping[str, str]) -> Path | None:
    from .private_tasks import tasks_enabled

    if environ.get(_TASKS) != "1" or not tasks_enabled():
        return None
    return _configured_private_root(environ, _TASKS_ROOT)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def telegram_private_web_daily(environ: Mapping[str, str]) -> int:
    raw = environ.get(_WEB_DAILY, "")
    return min(int(raw), 100) if re.fullmatch(r"[0-9]{1,3}", raw) else 0


_installed_pilot: TelegramPrivateTextPilot | None = None


def installed_private_pilot() -> TelegramPrivateTextPilot | None:
    return _installed_pilot


def install_configured_telegram_private_pilot(
    register: Callable[..., type[Matcher]],
    *,
    environ: Mapping[str, str] = os.environ,
    complete: TelegramCompletion = _complete,
) -> type[Matcher] | None:
    """Register only when the operator explicitly provisions every identity.

    Reads local operator settings for each check. This list is the local
    guest-admission source; WebUI credentials and QQ matches never grant access.
    An optional private task list and note are user-managed.
    Reminder creation is an explicit default-off setting with the shared scheduler.
    No separate scheduler is installed.
    """
    if not _settings(environ).pilot_enabled:
        return None

    def settings() -> TelegramPrivatePilotSettings:
        return _settings(environ)

    def web_daily() -> int:
        return telegram_private_web_daily(environ)

    from .telegram_private_reminders import reminder_root

    def tasks_root() -> Path | None:
        return telegram_private_task_root(environ)

    pilot: TelegramPrivateTextPilot = build_telegram_private_text_pilot(
        settings=settings,
        session=get_session,
        complete=complete,
        # Candidates only: native per-leaf ports still have to grant this turn.
        tools=[
            *available_tools(),
            *(
                TOOLS_BY_NAME[n]
                for n in ("tasks", "delegate_task", "delegate_project", "bot_status")
            ),
        ],
        tasks_root=tasks_root,
        agenda_root=telegram_private_agenda_root(environ),
        profile_root=telegram_private_profile_root(environ),
        memory_root=_configured_private_root(environ, _MEMORY_ROOT),
        reminders_root=lambda: reminder_root(environ),
        web_daily=web_daily,
    )
    matcher = register(pilot, clock=_utc_now)
    if environ is os.environ:
        global _installed_pilot  # noqa: PLW0603 - the registered production pilot
        _installed_pilot = pilot
    return matcher
