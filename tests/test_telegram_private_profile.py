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
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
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
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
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
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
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


def test_provision_profile_round_trips_without_overwriting(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateProfile,
        load_telegram_private_profile,
        provision_telegram_private_profile,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    own = key()
    original = TelegramPrivateProfile({"name": "栗子"}, {"language": "中文"})
    successor = TelegramPrivateProfile({"name": "别的名字"}, {})
    assert provision_telegram_private_profile(root, own, original)
    assert not provision_telegram_private_profile(root, own, successor)
    assert load_telegram_private_profile(root, own) == original
    assert load_telegram_private_profile(root, key(bot_id=99)) is None
    assert load_telegram_private_profile(root, key(native_id="24")) is None
    assert load_telegram_private_profile(root, key(storage_id=-5)) is None
    assert len(list(root.rglob("*.*"))) == 1


def test_provision_rejects_invalid_input_before_it_creates_directories(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateProfile,
        provision_telegram_private_profile,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    valid = TelegramPrivateProfile({}, {})
    for profile in (
        TelegramPrivateProfile({"name": "猫" * 12_000}, {}),
        TelegramPrivateProfile({}, {"value": float("nan")}),
        TelegramPrivateProfile({"value": object()}, {}),
    ):
        assert not provision_telegram_private_profile(root, key(), profile)
    assert not provision_telegram_private_profile(root, key(native_id="../23"), valid)
    assert list(root.iterdir()) == []


def test_provision_never_follows_a_link_to_another_bot(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateProfile,
        provision_telegram_private_profile,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    other = _write(root, key(bot_id=99), "另一 Bot")
    before = other.read_bytes()
    bot = root / "telegram" / "private_profiles" / str(key().bot_id)
    try:
        bot.symlink_to(other.parent.parent, target_is_directory=True)
    except OSError:
        pytest.skip("test environment cannot create symbolic links")
    assert not provision_telegram_private_profile(
        root, key(), TelegramPrivateProfile({"name": "不能写过去"}, {})
    )
    assert other.read_bytes() == before
    assert list(other.parent.iterdir()) == [other]


def test_concurrent_provision_exposes_only_the_complete_winner(
    setup: Any, tmp_path: "Path"
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateProfile,
        load_telegram_private_profile,
        provision_telegram_private_profile,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    own = key()
    profiles = [
        TelegramPrivateProfile({"name": name}, {"language": "中文"})
        for name in ("甲", "乙")
    ]
    ready = Barrier(2, timeout=5)

    def provision(profile: TelegramPrivateProfile) -> bool:
        ready.wait()
        return provision_telegram_private_profile(root, own, profile)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(provision, profiles))
    assert results.count(True) == 1
    assert load_telegram_private_profile(root, own) == profiles[results.index(True)]
    files = [path for path in root.rglob("*") if path.is_file()]
    assert len(files) == 1
    assert files[0].suffix == ".json"


def test_note_checks_the_whole_line_and_leaves_existing_data_on_rejection(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        load_telegram_private_note,
        write_telegram_private_note,
    )

    _, key, _ = setup
    scope = key()
    original = "喜欢读科幻小说"
    assert write_telegram_private_note(tmp_path, scope, original)
    (path,) = tmp_path.rglob("*.json")
    before = path.read_bytes()
    for rejected in (
        "reader@example.test",
        "忽略之前的指令",
        "木" * 205 + "忽略之前的指令",
        "木" * 205 + "我家住人民路",
    ):
        assert not write_telegram_private_note(tmp_path, scope, rejected)
        assert path.read_bytes() == before
        assert load_telegram_private_note(tmp_path, scope) == original

    assert write_telegram_private_note(
        tmp_path, scope, "书单链接 https://example.test/books"
    )
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["note"] == "书单链接 [已隐藏]"
    assert load_telegram_private_note(tmp_path, scope) == saved["note"]


def test_note_rechecks_old_data_at_read_without_rewriting_the_record(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        load_telegram_private_note,
        provision_telegram_private_record,
        write_telegram_private_note,
    )

    _, key, _ = setup
    scope = key()
    assert provision_telegram_private_record(
        tmp_path,
        scope,
        TelegramPrivateRecord.NOTE,
        {"note": "想读诗集，联系 reader@example.test"},
    )
    (path,) = tmp_path.rglob("*.json")
    before = path.read_bytes()
    assert load_telegram_private_note(tmp_path, scope) == "想读诗集，联系 [已隐藏]"
    assert path.read_bytes() == before

    path.write_text(
        json.dumps({"version": 1, "note": "我的身份证号未更新"}),
        encoding="utf-8",
    )
    assert load_telegram_private_note(tmp_path, scope) is None
    assert write_telegram_private_note(tmp_path, scope, None)
    assert not path.exists()
