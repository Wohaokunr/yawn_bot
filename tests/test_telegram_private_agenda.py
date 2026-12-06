"""Synthetic task and reminder records are never shared with QQ or other scopes."""

import json
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import pytest
from test_telegram_private_history import platform, setup

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["platform", "setup"]


def _write(root: "Path", key: Any, items: list[object]) -> "Path":
    path = (
        root
        / "telegram"
        / "private_agendas"
        / str(key.bot_id)
        / key.actor.user.platform_id
        / f"{key.actor.storage_user_id}.json"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "items": items}), encoding="utf-8")
    return path


def _row(**changes: object) -> dict[str, object]:
    return {
        "id": 1,
        "kind": "reminder",
        "title": "交作业",
        "due_at": "2026-12-08T05:13:00Z",
        "done": False,
        **changes,
    }


def test_agenda_reads_only_the_exact_identity_and_namespace(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        load_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        load_telegram_private_profile,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    own = key()
    _write(root, key(bot_id=99), [_row()])
    _write(root, key(native_id="24"), [_row()])
    _write(root, key(storage_id=-5), [_row()])
    (root / f"{own.actor.storage_user_id}.json").write_text(
        json.dumps({"version": 1, "items": [_row()]}), encoding="utf-8"
    )
    assert load_telegram_private_agenda(root, own) is None

    path = _write(root, own, [_row(), _row(id=2, kind="task", due_at=None, done=True)])
    before = path.read_bytes()
    assert load_telegram_private_agenda(root, own) == (
        TelegramAgendaItem(
            1,
            "reminder",
            "交作业",
            datetime(2026, 12, 8, 5, 13, tzinfo=timezone.utc),
            done=False,
        ),
        TelegramAgendaItem(2, "task", "交作业", None, done=True),
    )
    assert load_telegram_private_profile(root, own) is None
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "items",
    [
        [_row(), _row()],
        [_row(id=True)],
        [_row(kind="project")],
        [_row(title="")],
        [_row(title="x" * 161)],
        [_row(due_at="2026-02-31T05:00:00Z")],
        [_row(due_at="2026-12-08T05:13:00")],
        [_row(due_at=None)],
        [_row(done=1)],
        [_row(id=i) for i in range(1, 34)],
    ],
)
def test_agenda_rejects_invalid_records_as_a_unit(
    setup: Any, tmp_path: "Path", items: list[object]
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        load_telegram_private_agenda,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    scope = key()
    _write(root, scope, items)
    assert load_telegram_private_agenda(root, scope) is None
    _write(root, scope, [])
    assert load_telegram_private_agenda(root, scope) == ()


def test_provision_agenda_validates_and_never_replaces(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        load_telegram_private_agenda,
        provision_telegram_private_agenda,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    scope = key()
    a = TelegramAgendaItem(1, "task", "第一项", None, done=False)
    naive = datetime(2026, 12, 8)  # noqa: DTZ001 - exercise rejection of naive times
    b = TelegramAgendaItem(2, "reminder", "第二项", naive, done=False)
    assert not provision_telegram_private_agenda(root, scope, (a, a))
    assert not provision_telegram_private_agenda(root, scope, (b,))
    assert list(root.iterdir()) == []
    assert provision_telegram_private_agenda(root, scope, (a,))
    assert not provision_telegram_private_agenda(root, scope, ())
    assert load_telegram_private_agenda(root, scope) == (a,)
    assert load_telegram_private_agenda(root, key(bot_id=99)) is None


def test_provision_agenda_keeps_an_aware_deadline_exact(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        load_telegram_private_agenda,
        provision_telegram_private_agenda,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    scope = key()
    local = datetime(2026, 12, 8, 18, 0, tzinfo=timezone(timedelta(hours=8)))
    reminder = TelegramAgendaItem(2, "reminder", "请记得", local, done=False)
    assert provision_telegram_private_agenda(root, scope, (reminder,))
    agenda = load_telegram_private_agenda(root, scope)
    assert agenda == (reminder,)
    assert agenda is not None and agenda[0].due_at is not None
    assert agenda[0].due_at.tzinfo is timezone.utc
