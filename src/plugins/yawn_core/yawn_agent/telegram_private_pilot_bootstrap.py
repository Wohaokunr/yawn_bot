"""Explicit, default-off service bootstrap for the Telegram text pilot."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from nonebot_plugin_orm import get_session
from openai import omit

from src.plugins.yawn_core import llm

from .private_tools import available_tools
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

    from .telegram_private_agent_identity import TelegramPrivateAgentIdentity
    from .telegram_private_text_pilot import TelegramPrivateTextPilot
    from .telegram_private_text_turn import TelegramCompletion


_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT"
_ENROLLMENT = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
_AGENDA_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT"
_PROFILE_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_PROFILE_ROOT"
_MEMORY_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_MEMORY_ROOT"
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
    return TelegramPrivatePilotSettings.from_enrollment(
        frozenset(entries), pilot_enabled=True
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


async def _complete(
    messages: list[ChatCompletionMessageParam],
    tools: list[ChatCompletionToolParam],
    *,
    tool_choice: str,
) -> ChatCompletionMessage | None:
    request = llm.resolve_llm_request("core_chat")
    client = llm.get_client(request.provider)
    if client is None:
        msg = "Telegram pilot AI provider is not configured"
        raise OSError(msg)
    reply = await client.chat.completions.create(
        model=request.model,
        messages=messages,
        tools=tools or omit,
        tool_choice="auto" if tools and tool_choice == "auto" else "none",
        max_tokens=llm.ai_config.ai_max_tokens,
        extra_body=request.extra_body,
    )
    return reply.choices[0].message if reply.choices else None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def install_configured_telegram_private_pilot(
    register: Callable[..., type[Matcher]],
    *,
    environ: Mapping[str, str] = os.environ,
    complete: TelegramCompletion = _complete,
) -> type[Matcher] | None:
    """Register only when the operator explicitly provisions every identity.

    Reads local operator settings for each check. This list is the local
    guest-admission source; WebUI credentials and QQ matches never grant access.
    Agenda and profile are read-only; an optional private note is user-managed.
    No scheduler is installed.
    """
    if not _settings(environ).pilot_enabled:
        return None

    def settings() -> TelegramPrivatePilotSettings:
        return _settings(environ)

    async def guest_allowed(actor: TelegramPrivateAgentIdentity) -> bool:
        snapshot = settings()
        if not snapshot.active or not snapshot.enrollment:
            return False
        return any(
            row.user_id == actor.user.platform_id
            and row.storage_user_id == actor.storage_user_id
            for row in snapshot.enrollment
        )

    pilot: TelegramPrivateTextPilot = build_telegram_private_text_pilot(
        settings=settings,
        session=get_session,
        guest_allowed=guest_allowed,
        complete=complete,
        tools=available_tools(),
        agenda_root=_configured_private_root(environ, _AGENDA_ROOT),
        profile_root=_configured_private_root(environ, _PROFILE_ROOT),
        memory_root=_configured_private_root(environ, _MEMORY_ROOT),
    )
    return register(pilot, clock=_utc_now)
