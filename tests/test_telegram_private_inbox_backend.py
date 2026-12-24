"""Shared private inbox storage with a disjoint Telegram principal, entirely offline."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from test_platform_identity import platform

if TYPE_CHECKING:
    from pathlib import Path

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )

__all__ = ["platform"]

_MIB = 1024 * 1024


def _scope(
    bot: int = 12, native_id: str = "100", canonical: int = 100
) -> TelegramTextHistoryKey:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )

    return TelegramTextHistoryKey(
        bot,
        agent_identity.TelegramPrivateAgentIdentity(
            ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, native_id), canonical
        ),
    )


@pytest.fixture
def inbox(
    platform: Any,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[Any, Any, AsyncMock, AsyncMock]:
    from src.plugins.yawn_core.yawn_agent.private import computer as private_computer
    from src.plugins.yawn_core.yawn_agent.sandbox import policy as sandbox_policy

    monkeypatch.setattr(sandbox_policy, "STATE_DIR", tmp_path)
    sandbox_policy.reset_state_for_tests()
    health = AsyncMock(
        return_value=(
            {
                "isolation": {"isolated": True},
                "max_upload_mb": 20,
                "features": ["upload_guard"],
            },
            None,
        )
    )

    async def write(
        _workspace: str, path: str, body: bytes, **_options: Any
    ) -> dict[str, Any]:
        return {"file": {"path": path, "size": len(body)}}

    upload = AsyncMock(side_effect=write)
    monkeypatch.setattr(private_computer, "cached_health", health)
    monkeypatch.setattr(private_computer.SandboxClient, "write_file", upload)
    return private_computer, sandbox_policy, health, upload


@pytest.mark.asyncio
async def test_inbox_writes_and_charges_only_exact_telegram_scope(inbox: Any) -> None:
    private, policy, _, upload = inbox
    scope = _scope()
    workspaces = {
        private.telegram_inbox_scope(candidate)
        for candidate in (
            scope,
            _scope(bot=13),
            _scope(native_id="101"),
            _scope(canonical=101),
        )
    }
    workspace = private.telegram_inbox_scope(scope)
    assert workspaces == {"tc-64-64", "td-64-64", "tc-65-64", "tc-64-65"}
    assert private.workspace_for_user(100) not in workspaces

    # The runner accepts at most 48 characters, including the most negative row.
    largest = _scope(9_999_999_999_999_999, "9999999999999999", -(2**63))
    assert len(private.telegram_inbox_scope(largest)) <= 48  # noqa: PLR2004

    policy.record_private_inbox(100, 41)
    load = AsyncMock(return_value=b"some data")
    assert (
        await private.import_scoped_private_document(
            scope,
            "notes.txt",
            size_bytes=9,
            load_bytes=load,
            before_attempt=AsyncMock(return_value=True),
        )
        == "sandbox:inbox/notes.txt"
    )
    upload.assert_awaited_once_with(
        workspace,
        "inbox/notes.txt",
        b"some data",
        quota_mb=policy.load_settings().private_disk_quota_mb,
        overwrite=False,
    )
    assert policy.private_usage(100)["inbox_bytes"] == 41  # noqa: PLR2004
    assert policy.private_inbox_bytes(workspace) == 9  # noqa: PLR2004
    assert all(
        not policy.private_inbox_bytes(other) for other in workspaces - {workspace}
    )


@pytest.mark.asyncio
async def test_revocation_before_write_leaves_no_file_or_usage(inbox: Any) -> None:
    private, policy, _health, upload = inbox
    scope = _scope()
    load = AsyncMock(return_value=b"content")
    assert (
        await private.import_scoped_private_document(
            scope,
            "user.txt",
            size_bytes=None,
            load_bytes=load,
            before_attempt=AsyncMock(side_effect=[True, True, False]),
        )
        is None
    )
    load.assert_awaited_once()
    upload.assert_not_awaited()
    assert policy.private_inbox_bytes(private.telegram_inbox_scope(scope)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "notice"),
    [
        ("old-runner", "暂未就绪"),
        ("closed", "没有开放"),
        ("daily", "额度不足"),
        ("local-limit", "单件入箱上限 1,048,576 字节"),
    ],
)
async def test_policy_and_local_limits_stop_before_download(
    inbox: Any, scenario: str, notice: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.sandbox.inbox import InboxError

    private, policy, health, upload = inbox
    scope = _scope()
    settings = policy.load_settings()
    size = 10
    if scenario == "old-runner":
        health.return_value[0]["features"] = []
    elif scenario == "closed":
        policy.save_settings(settings.model_copy(update={"private_inbox": False}))
    elif scenario == "daily":
        policy.save_settings(settings.model_copy(update={"private_inbox_daily_mb": 1}))
        policy.record_private_inbox_for_scope(private.telegram_inbox_scope(scope), _MIB)
    elif scenario == "local-limit":
        policy.save_settings(
            settings.model_copy(update={"private_inbox_max_file_mb": 1})
        )
        size = _MIB + 1

    load = AsyncMock()
    with pytest.raises(InboxError, match=notice):
        await private.import_scoped_private_document(
            scope,
            "data.bin",
            size_bytes=size,
            load_bytes=load,
            before_attempt=AsyncMock(return_value=True),
        )
    load.assert_not_awaited()
    upload.assert_not_awaited()


@pytest.mark.asyncio
async def test_telegram_download_limit_is_not_reported_as_runner_limit(
    inbox: Any,
) -> None:
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError

    private, _, health, upload = inbox
    load = AsyncMock()
    with pytest.raises(MediaSizeLimitError, match=r"无法下载「big\.bin」.*20 MiB"):
        await private.import_scoped_private_document(
            _scope(),
            "big.bin",
            size_bytes=20 * _MIB + 1,
            load_bytes=load,
            before_attempt=AsyncMock(return_value=True),
        )
    load.assert_not_awaited()
    upload.assert_not_awaited()
    health.assert_not_awaited()


@pytest.mark.asyncio
async def test_unconfirmed_runner_write_is_not_receipted_or_charged(inbox: Any) -> None:
    from src.plugins.yawn_core.yawn_agent.sandbox.client import SandboxError

    private, policy, _, upload = inbox
    upload.side_effect = None
    upload.return_value = {"file": {"path": "inbox/wrong.txt", "size": 5}}
    scope = _scope()
    with pytest.raises(SandboxError, match="未确认"):
        await private.import_scoped_private_document(
            scope,
            "file.txt",
            size_bytes=5,
            load_bytes=AsyncMock(return_value=b"hello"),
            before_attempt=AsyncMock(return_value=True),
        )
    upload.assert_awaited_once()
    assert policy.private_inbox_bytes(private.telegram_inbox_scope(scope)) == 0
