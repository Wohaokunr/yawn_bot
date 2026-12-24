"""Use the original reminder calculator without creating any scheduled work."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from test_telegram_private_history import platform, setup

__all__ = ["platform", "setup"]

_NOW = datetime(2026, 12, 7, 23, 50, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_scoped_preview_is_the_existing_private_rule_and_never_reads_records(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule as private_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule_tool as private_schedule_tool,
    )
    from src.plugins.yawn_core.yawn_agent.schedule import policy as schedule_policy

    _, key, _ = setup
    own = key()
    verified = AsyncMock(return_value=own)
    forbidden = Mock(
        side_effect=AssertionError("preview does not read or write reminders")
    )
    for target, name in (
        (private_organizer.store, "load"),
        (private_organizer.store, "update"),
        (private_organizer, "add_reminder"),
        (private_schedule, "collect_due"),
        (private_schedule, "finish"),
    ):
        monkeypatch.setattr(target, name, forbidden)
    monkeypatch.setattr(
        private_organizer,
        "_schedule_settings",
        schedule_policy.ScheduleSettings,
    )
    current = _NOW.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    qq_context = SimpleNamespace(now=current)
    for args in (
        {"action": "preview", "in_minutes": 20},
        {
            "action": "preview",
            "kind": "weekly",
            "times": ["09:00"],
            "weekdays": [2],
            "max_runs": 2,
        },
    ):
        original = await private_schedule_tool.schedules_tool(args, qq_context)
        old_entry = private_organizer.reminders(17, args, current)
        assert original == old_entry
        scoped = await private_schedule_tool.scoped_schedule_preview(
            own, args, now=_NOW, current_scope=verified
        )
        assert scoped == {
            **original,
            "timezone": "Asia/Shanghai",
            "note": "仅预览，未设置提醒，不会发送。",
        }
    once = await private_schedule_tool.scoped_schedule_preview(
        own, {"action": "preview", "in_minutes": 20}, now=_NOW, current_scope=verified
    )
    assert once["first"] == "2026-12-08 08:10" and once["next_times"] == [once["first"]]
    assert "done" not in once and "id" not in once
    forbidden.assert_not_called()


@pytest.mark.asyncio
async def test_preview_rejects_other_scopes_my_data_and_any_mutation(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule_tool as private_schedule_tool,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import (
        ERROR_INVALID_ARGS,
        ERROR_PERMISSION,
        ToolError,
    )

    _, key, _ = setup
    own = key()
    forbidden = Mock(
        side_effect=AssertionError("unauthorized preview reached calculator")
    )
    monkeypatch.setattr(private_organizer, "preview_reminder", forbidden)
    args = {"action": "preview", "in_minutes": 15}
    for current in (None, key(bot_id=99), key(native_id="24"), key(storage_id=-5)):
        with pytest.raises(ToolError) as denied:
            await private_schedule_tool.scoped_schedule_preview(
                own, args, now=_NOW, current_scope=AsyncMock(return_value=current)
            )
        assert denied.value.code == ERROR_PERMISSION

    verified = AsyncMock(return_value=own)
    for invalid in (
        {**args, "action": "add"},
        {**args, "action": "list"},
        {**args, "action": "history"},
        {**args, "group": "other"},
        {**args, "ref": "p42"},
        {**args, "mode": "agent"},
        {**args, "content": "never persist"},
        {**args, "in_minutes": 0},
    ):
        with pytest.raises(ToolError) as rejected:
            await private_schedule_tool.scoped_schedule_preview(
                own, invalid, now=_NOW, current_scope=verified
            )
        assert rejected.value.code == ERROR_INVALID_ARGS
    verified.assert_not_awaited()
    forbidden.assert_not_called()


@pytest.mark.asyncio
async def test_reuses_original_rule_limits(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule_tool as private_schedule_tool,
    )
    from src.plugins.yawn_core.yawn_agent.schedule import policy as schedule_policy
    from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_QUOTA, ToolError

    _, key, _ = setup
    own = key()
    monkeypatch.setattr(
        private_organizer,
        "_schedule_settings",
        lambda: schedule_policy.ScheduleSettings(private_min_interval_minutes=15),
    )
    with pytest.raises(ToolError) as unsafely_frequent:
        await private_schedule_tool.scoped_schedule_preview(
            own,
            {"action": "preview", "kind": "interval", "every_minutes": 10},
            now=_NOW,
            current_scope=AsyncMock(return_value=own),
        )
    assert unsafely_frequent.value.code == ERROR_QUOTA
