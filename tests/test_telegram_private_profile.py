"""Synthetic, platform-scoped profile fixtures; no actual personal data."""

import json
from typing import TYPE_CHECKING, Any

import pytest
from test_telegram_private_history import platform, setup

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["platform", "setup"]


def _write(root: "Path", scope: Any, persona: str) -> "Path":
    path = (
        root
        / "telegram"
        / "private_profiles"
        / str(scope.bot_id)
        / scope.actor.user.platform_id
        / f"{scope.actor.storage_user_id}.json"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "persona": {"name": persona},
                "preferences": {"language": "中文"},
                "tasks": ["not part of this view"],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_profile_never_falls_back_to_qq_another_bot_user_or_mapping(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        load_telegram_private_profile,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    own = key()
    (root / "23.json").write_text('{"persona":{"name":"QQ"}}', encoding="utf-8")
    _write(root, key(bot_id=99), "另一 Bot")
    _write(root, key(native_id="24"), "另一用户")
    _write(root, key(storage_id=-5), "旧绑定")
    assert load_telegram_private_profile(root, own) is None

    path = _write(root, own, "当前身份")
    before = path.read_bytes()
    profile = load_telegram_private_profile(root, own)
    assert profile is not None
    assert profile.persona == {"name": "当前身份"}
    assert profile.preferences == {"language": "中文"}
    assert path.read_bytes() == before
    assert load_telegram_private_profile(root, key(native_id="../23")) is None


def test_profile_ignores_missing_invalid_and_overlarge_records(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        load_telegram_private_profile,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    own = key()
    path = _write(root, own, "当前身份")
    for raw in (
        b"not JSON",
        b"[]",
        b'{"version":true,"persona":{},"preferences":{}}',
        b'{"version":2,"persona":{},"preferences":{}}',
        b'{"version":1,"persona":[],"preferences":{}}',
        b'{"version":1,"persona":{}}',
        b"x" * 40_000,
    ):
        path.write_bytes(raw)
        assert load_telegram_private_profile(root, own) is None


def test_profile_rejects_a_link_in_place_of_the_expected_file(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        load_telegram_private_profile,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    own = key()
    expected = _write(root, own, "当前身份")
    destination = _write(root, key(bot_id=99), "另一 Bot")
    expected.unlink()
    try:
        expected.symlink_to(destination)
    except OSError:
        pytest.skip("test environment cannot create symbolic links")
    assert load_telegram_private_profile(root, own) is None
