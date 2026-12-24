"""QQ and Telegram use the real private-computer executor and a mock runner."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx
import pytest
from test_platform_identity import platform
from test_telegram_private_inbox_backend import _scope

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

__all__ = ["platform"]

_QQ = 100
_LIST = {"action": "list", "prefix": "inbox/"}


@pytest.fixture
def runner(
    platform: Any,  # noqa: ARG001 - initialize the real plugin
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[tuple[Any, Any, list[httpx.Request], dict[str, Any]]]:
    from src.plugins.yawn_core.yawn_agent.private import computer as private_computer
    from src.plugins.yawn_core.yawn_agent.sandbox import (
        client as sandbox_client,
    )
    from src.plugins.yawn_core.yawn_agent.sandbox import (
        policy as sandbox_policy,
    )

    monkeypatch.setattr(sandbox_policy, "STATE_DIR", tmp_path)
    monkeypatch.setenv("AGENT_SANDBOX_URL", "http://runner.invalid")
    sandbox_policy.reset_state_for_tests()
    sandbox_client.reset_health_cache()
    requests: list[httpx.Request] = []
    health = {
        "isolation": {"isolated": True},
        "network": {
            "attached": True,
            "control": True,
            "default_allowed": True,
            "block_private": True,
        },
    }
    owned = {
        "p100": "inbox/qq-file.txt",
        private_computer.telegram_inbox_scope(_scope()): "inbox/telegram-file.txt",
    }

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        path = request.url.path
        if path == "/v1/health":
            return httpx.Response(200, json={"data": health})
        assert path.startswith("/v1/workspaces/") and path.endswith("/files")
        assert request.url.params["limit"] == "40"
        file = owned.get(path.split("/")[3])
        items = [{"path": file, "kind": "text", "size": 8}] if file else []
        return httpx.Response(200, json={"data": {"items": items, "total": len(items)}})

    def client(endpoint: Any, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=endpoint.url,
            transport=httpx.MockTransport(respond),
            timeout=timeout,
        )

    monkeypatch.setattr(sandbox_client, "_client", client)
    try:
        yield private_computer, sandbox_policy, requests, health
    finally:
        sandbox_policy.reset_state_for_tests()
        sandbox_client.reset_health_cache()


@pytest.mark.asyncio
async def test_shared_backend_lists_only_the_exact_private_workspace(
    runner: Any,
) -> None:
    private, _policy, requests, _health = runner
    allow = AsyncMock(return_value=True)
    qq = await private.execute_computer_tool("computer_files", _LIST, _QQ)
    tg = await private.execute_computer_tool(
        "computer_files", _LIST, telegram_scope=_scope(), before_attempt=allow
    )
    for result, name in ((qq, "qq-file"), (tg, "telegram-file")):
        (file,) = result["files"]
        assert file["ref"] == f"sandbox:inbox/{name}.txt" and file["from_chat"]
        assert "content" not in file and result["total"] == 1

    alternate = (_scope(bot=13), _scope(native_id="101"), _scope(canonical=101))
    for owner in alternate:
        listing = await private.execute_computer_tool(
            "computer_files", _LIST, telegram_scope=owner, before_attempt=allow
        )
        assert listing["files"] == []
    files = [request for request in requests if request.url.path.endswith("/files")]
    assert [r.url.path for r in files] == [
        "/v1/workspaces/p100/files",
        "/v1/workspaces/tc-64-64/files",
        "/v1/workspaces/td-64-64/files",
        "/v1/workspaces/tc-65-64/files",
        "/v1/workspaces/tc-64-65/files",
    ]
    assert all(request.url.params["prefix"] == "inbox/" for request in files)


@pytest.mark.asyncio
async def test_info_shows_own_inbox_quota_and_catalog_remains_read_only(
    runner: Any,
) -> None:
    private, policy, requests, _health = runner
    allow = AsyncMock(return_value=True)
    scope = _scope()
    qq_bytes, telegram_bytes = 41, 9
    policy.record_private_inbox(_QQ, qq_bytes)
    policy.record_private_inbox_for_scope(
        private.telegram_inbox_scope(scope), telegram_bytes
    )
    policy.record_private_inbox_for_scope(
        private.telegram_inbox_scope(_scope(bot=13)), 90
    )

    async def tg(name: str, args: dict[str, Any]) -> Any:
        return await private.execute_computer_tool(
            name, args, telegram_scope=scope, before_attempt=allow
        )

    args = {"action": "info"}
    qq = await private.execute_computer_tool("computer_files", args, _QQ)
    status = await tg("computer_files", args)
    assert qq["quota"]["inbox_bytes"] == qq_bytes and qq["network"]["online"] is True
    assert status["quota"] == {"inbox_bytes": telegram_bytes}
    assert status["available"] and status["execution_available"] is False
    assert status["network"]["online"] is False and "language" not in status
    for args in ({"action": "list"}, {"action": "open", "pack": "net"}):
        catalog = await tg("computer_kits", args)
        baseline = await private.execute_computer_tool("computer_kits", args, _QQ)
        key = "packs" if args["action"] == "list" else "capabilities"
        assert catalog[key] == baseline[key]
        assert catalog["execution_available"] is False and "next" not in catalog
    assert [request.url.path for request in requests] == ["/v1/health"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("run_code", {"code": "1"}),
        ("computer_do", {"capability": "math.eval"}),
        ("computer_files", {"action": "read", "path": "inbox/report.txt"}),
        ("computer_files", {"action": "delete", "path": "inbox/report.txt"}),
        ("computer_files", {"action": "list", "workspace": "p100"}),
        ("computer_kits", {"action": "run", "pack": "net"}),
    ],
)
async def test_telegram_execution_content_deletion_and_workspace_injection_fail_closed(
    runner: Any, tool: str, arguments: dict[str, Any]
) -> None:
    private, _policy, requests, _health = runner
    allow = AsyncMock(return_value=True)
    with pytest.raises(private.ToolError) as err:
        await private.execute_computer_tool(
            tool, arguments, telegram_scope=_scope(), before_attempt=allow
        )
    assert err.value.code in {"permission", "invalid_args"}
    assert requests == []
    allow.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("decisions", "paths"),
    [
        ([False], []),
        ([True, False], ["/v1/health"]),
        ([True, True, False], ["/v1/health", "/v1/workspaces/tc-64-64/files"]),
    ],
)
async def test_authorization_is_required_before_and_after_listing(
    runner: Any, decisions: list[bool], paths: list[str]
) -> None:
    private, _policy, requests, _health = runner
    with pytest.raises(private.ToolError) as denied:
        await private.execute_computer_tool(
            "computer_files",
            _LIST,
            telegram_scope=_scope(),
            before_attempt=AsyncMock(side_effect=decisions),
        )
    assert denied.value.code == "permission" and "telegram-file" not in str(
        denied.value
    )
    assert [request.url.path for request in requests] == paths


@pytest.mark.asyncio
async def test_telegram_requires_unambiguous_scope_and_existing_runner_policy(
    runner: Any,
) -> None:
    private, policy, requests, health = runner
    allow = AsyncMock(return_value=True)
    for extra in ({"user_id": _QQ, "before_attempt": allow}, {}):
        with pytest.raises(private.ToolError) as denied:
            await private.execute_computer_tool(
                "computer_files", _LIST, telegram_scope=_scope(), **extra
            )
        assert denied.value.code == "permission"
    assert requests == []

    healthy = policy.load_settings()
    policy.save_settings(healthy.model_copy(update={"private_enabled": False}))
    with pytest.raises(private.ToolError):
        await private.execute_computer_tool(
            "computer_files", _LIST, telegram_scope=_scope(), before_attempt=allow
        )
    assert requests == []

    policy.save_settings(healthy.model_copy(update={"allow_unisolated": False}))
    health["isolation"] = {"isolated": False}
    with pytest.raises(private.ToolError) as unsafe:
        await private.execute_computer_tool(
            "computer_files", _LIST, telegram_scope=_scope(), before_attempt=allow
        )
    assert unsafe.value.code == "permission"
    assert [request.url.path for request in requests] == ["/v1/health"]
