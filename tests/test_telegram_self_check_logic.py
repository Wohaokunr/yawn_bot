"""Offline contracts for Telegram startup self-checks."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, call

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import yawn_telegram_self_check as checks


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ()),
        ("", ()),
        (" \t", ()),
        (" -1, -22, -1,-1001234567890 ", (-1, -22, -1001234567890)),
        ("-1,-2,-3,-4,-5,-1", (-1, -2, -3, -4, -5)),
        (str(-((1 << 52) - 1)), (-((1 << 52) - 1),)),
    ],
)
def test_parse_valid(value: object, expected: tuple[int, ...]) -> None:
    assert checks.parse_self_check_groups(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        1,
        True,
        [-1],
        "0",
        "-0",
        "1",
        "-01",
        "+1",
        "-１",  # noqa: RUF001 -- explicitly reject full-width digits
        "-2\n",
        "-1.5",
        "-1,",
        ",-1",
        "-1,, -2",
        "-1,https://example.org/",
        "@samplegroup",
        "-1,-2,-3,-4,-5,-6",
        str(-(1 << 52)),
        "-" + "9" * 1000,
    ],
)
def test_parse_rejects_entire_invalid_config(value: object) -> None:
    assert checks.parse_self_check_groups(value) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("600:-1", (("600", -1),)),
        ("600:-1, 600:-2,601:-3", (("600", -1), ("600", -2), ("601", -3))),
        ("600:-1,601:-1", ()),
        ("600:-1,600:-1", ()),
        ("600:-1,", ()),
        ("600:-1,0:-3", ()),
        ("600:-1,600:-2,600:-3,600:-4,600:-5,600:-6", ()),
    ],
)
def test_capture_roster_is_explicit_and_unambiguous(
    raw: str, expected: tuple[tuple[str, int], ...]
) -> None:
    assert checks.parse_capture_targets(raw) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, "disabled"),
        (False, "enabled"),
        (None, "unknown"),
        (1, "unknown"),
        (0, "unknown"),
        ("true", "unknown"),
    ],
)
def test_privacy_requires_literal_bool(value: object, expected: str) -> None:
    assert checks.privacy_state(value) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("roles", "expected"),
    [
        ([], "not_configured"),
        (["administrator", "creator"], "admin"),
        (["administrator", None], "unknown"),
        (["member", None], "not_admin"),
        (["administrator", "restricted"], "not_admin"),
        (["left"], "not_admin"),
        (["kicked"], "not_admin"),
        (["admin"], "unknown"),
        ([{"status": "creator"}], "unknown"),
        ([RuntimeError("private-response"), "member"], "not_admin"),
        ([RuntimeError("private-response"), "administrator"], "unknown"),
    ],
)
async def test_group_admin_aggregation(roles: list[object], expected: str) -> None:
    groups = tuple(-i for i in range(1, len(roles) + 1))
    get_role = AsyncMock(side_effect=roles)
    assert await checks.check_group_admin(groups, get_role) == expected
    assert get_role.await_args_list == [call(g) for g in groups]


@pytest.mark.asyncio
@pytest.mark.parametrize("groups", [(-1, -2, -3, -4, -5, -6), (1,), (-(1 << 52),)])
async def test_invalid_targets_never_probed(groups: tuple[int, ...]) -> None:
    get_role = AsyncMock()
    assert await checks.check_group_admin(groups, get_role) == "unknown"
    get_role.assert_not_awaited()


@pytest.mark.asyncio
async def test_timeout_cancels_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "_ROLE_TIMEOUT_SECONDS", 0.02)
    cancelled = asyncio.Event()

    async def slow(_: int) -> str:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return "administrator"

    assert await checks.check_group_admin((-1,), slow) == "unknown"
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_cancellation_is_not_a_diagnostic() -> None:
    with pytest.raises(asyncio.CancelledError):
        await checks.check_group_admin(
            (-1,), AsyncMock(side_effect=asyncio.CancelledError)
        )
