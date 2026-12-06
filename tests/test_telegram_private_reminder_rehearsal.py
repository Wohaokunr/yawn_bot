"""Exercise stored due reminders through guarded, mocked Telegram HTTP."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.drivers import Response
from test_telegram_private_history import platform, setup
from test_telegram_text_pacer_integration import _bot, runtime

if TYPE_CHECKING:
    from pathlib import Path

    from nonebot.drivers import Request

    from src.yawn_telegram_adapter import Adapter

__all__ = ["platform", "runtime", "setup"]

_START = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
_END = _START + timedelta(minutes=1)


def _snapshot(root: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in root.rglob("*.json")}


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [False, True], ids=["receipt", "unknown-outcome"])
async def test_sweep_does_not_repeat_a_claimed_reminder(
    runtime: tuple[Adapter, Any],
    setup: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    timeout: bool,
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_reminder_rehearsal import (
        TelegramPrivateReminderRehearsal,
        TelegramReminderSweep,
    )

    adapter, _ = runtime
    _, key, _ = setup
    own = key()
    for scope, title in [(own, "本人的提醒"), (key(native_id="24"), "另一个人")]:
        assert provision_telegram_private_agenda(
            tmp_path,
            scope,
            (TelegramAgendaItem(5, "reminder", title, _END, done=False),),
        )
    original = _snapshot(tmp_path)
    calls: list[tuple[str, str]] = []

    async def authorize() -> Any:
        return own

    async def request(_adapter: TelegramAdapter, req: Request) -> Response:
        calls.append((req.json["chat_id"], req.json["text"]))
        if timeout:
            raise TimeoutError
        return Response(
            200,
            content=b'{"ok":true,"result":{"message_id":7,"chat":{"type":"private","id":23}}}',
        )

    monkeypatch.setattr(TelegramAdapter, "request", request)
    rehearsal = TelegramPrivateReminderRehearsal(
        _bot(adapter, "12"), own, root=tmp_path, authorize=authorize
    )
    parallel = TelegramPrivateReminderRehearsal(
        _bot(adapter, "12"), own, root=tmp_path, authorize=authorize
    )
    first, repeat = await asyncio.gather(
        rehearsal.sweep(after=_START, through=_END),
        parallel.sweep(after=_START, through=_END),
    )
    expected = (
        TelegramReminderSweep(0, "unconfirmed")
        if timeout
        else TelegramReminderSweep(1, "finished")
    )
    assert first == expected
    assert not repeat.sent
    assert repeat.status in {expected.status, "unconfirmed"}
    assert calls == [("23", "提醒：本人的提醒")]
    restarted = TelegramPrivateReminderRehearsal(
        _bot(adapter, "12"), own, root=tmp_path, authorize=authorize
    )
    assert await restarted.sweep(after=_START, through=_END) == TelegramReminderSweep(
        0, expected.status
    )
    assert calls == [("23", "提醒：本人的提醒")]
    assert all(path.read_bytes() == data for path, data in original.items())


@pytest.mark.asyncio
async def test_changed_scope_after_read_never_sends(
    runtime: tuple[Adapter, Any],
    setup: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_reminder_rehearsal import (
        TelegramPrivateReminderRehearsal,
        TelegramReminderSweep,
    )

    adapter, _ = runtime
    _, key, _ = setup
    own = key()
    assert provision_telegram_private_agenda(
        tmp_path, own, (TelegramAgendaItem(5, "reminder", "本人", _END, done=False),)
    )
    identities = iter((own, key(storage_id=-9)))

    async def authorize() -> Any:
        return next(identities)

    async def unexpected(_adapter: TelegramAdapter, _req: Request) -> Response:
        pytest.fail("Identity changed: no private message may reach HTTP")

    monkeypatch.setattr(TelegramAdapter, "request", unexpected)
    rehearsal = TelegramPrivateReminderRehearsal(
        _bot(adapter, "12"), own, root=tmp_path, authorize=authorize
    )
    assert await rehearsal.sweep(after=_START, through=_END) == TelegramReminderSweep(
        0, "denied"
    )
    with pytest.raises(ValueError, match="does not match"):
        TelegramPrivateReminderRehearsal(
            _bot(adapter, "34"), own, root=tmp_path, authorize=authorize
        )
