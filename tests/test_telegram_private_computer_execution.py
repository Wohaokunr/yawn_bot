"""Exercise shared Python/capability dispatch, never starting a real runner."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx
import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Response
from test_platform_identity import platform
from test_telegram_private_inbox_backend import _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]

_USER = 100
_ARITHMETIC = {"code": "print(2 + 3)"}
_NO_DATA = {"stdout": "", "stderr": "", "files": [], "exit_code": None, "network": {}}


@pytest.fixture
def execution(
    platform: Any,  # noqa: ARG001 - initialize the plugin
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[SimpleNamespace]:
    from src.plugins.yawn_core.yawn_agent.private import computer as private
    from src.plugins.yawn_core.yawn_agent.sandbox import (
        client as sandbox_client,
    )
    from src.plugins.yawn_core.yawn_agent.sandbox import (
        policy as sandbox_policy,
    )

    monkeypatch.setenv("AGENT_SANDBOX_URL", "unix:///synthetic-runner.sock")
    monkeypatch.setattr(sandbox_policy, "STATE_DIR", tmp_path)
    sandbox_policy.reset_state_for_tests()
    sandbox_client.reset_health_cache()
    sandbox_policy.save_settings(
        sandbox_policy.SandboxSettings(member_cooldown_seconds=0)
    )
    monkeypatch.setattr(private, "_BUSY_RETRY_SECONDS", 0)
    state = SimpleNamespace(
        private=private,
        policy=sandbox_policy,
        paths=[],
        requests=[],
        receipts=[],
        files={},
        health={
            "isolation": {
                "isolated": True,
                "transport": "unix",
                "network_interfaces": [],
                "checks": {
                    "network_disabled": True,
                    "privilege_drop": True,
                    "readonly_root": True,
                    "no_new_privileges": True,
                },
            },
            "network": {"attached": False},
            "accepting_runs": True,
            "features": ["network_policy"],
        },
    )

    def respond(request: httpx.Request) -> httpx.Response:
        state.paths.append((request.method, request.url.path))
        if request.url.path == "/v1/health":
            assert request.method == "GET"
            return httpx.Response(200, json={"data": state.health})
        if request.method == "GET" and request.url.path.endswith("/files"):
            rows = [
                {"path": path, "size": len(body)}
                for (uri, path), body in state.files.items()
                if uri + "s" == request.url.path
            ]
            return httpx.Response(
                200, json={"data": {"items": rows, "total": len(rows)}},
            )
        if request.method == "GET" and request.url.path.endswith("/file"):
            payload = state.files[(request.url.path, request.url.params["path"])]
            return httpx.Response(200, content=payload, headers={"X-File-Kind": "text"})
        if request.method == "DELETE" and request.url.path.endswith("/regular-file"):
            assert "delete_file_only" in state.health["features"]
            path = request.url.params["path"]
            key = (request.url.path.removesuffix("regular-file") + "file", path)
            state.files.pop(key)
            return httpx.Response(200, json={"data": {"removed": 1}})
        assert request.method == "POST" and request.url.path == "/v1/run"
        body = json.loads(request.content)
        state.requests.append(body)
        receipt = state.receipts.pop(0) if state.receipts else {}
        if receipt == "timeout":
            msg = "lost synthetic receipt"
            raise httpx.ReadTimeout(msg, request=request)
        result = {
            "workspace": body["workspace"],
            "run_id": "aabbccddaabbccdd",
            "status": "ok",
            "exit_code": 0,
            "stdout": "5",
            "files": [],
            "network": {"allowed": body.get("network"), "enforced": True},
            **receipt,
        }
        return httpx.Response(200, json={"data": result})

    def client(_endpoint: Any, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="http://mock-runner.invalid",
            transport=httpx.MockTransport(respond),
            timeout=timeout,
        )

    monkeypatch.setattr(sandbox_client, "_client", client)
    try:
        yield state
    finally:
        sandbox_client.reset_health_cache()
        sandbox_policy.reset_state_for_tests()


async def _telegram(
    run: SimpleNamespace,
    *,
    scope: Any = None,
    authorization: Any = None,
    tool: str = "run_code",
    args: dict[str, Any] | None = None,
) -> Any:
    return await run.private.execute_computer_tool(
        tool,
        _ARITHMETIC if args is None else args,
        telegram_scope=scope if scope is not None else _scope(),
        before_attempt=AsyncMock(return_value=True),
        before_execute=authorization
        if authorization is not None
        else AsyncMock(return_value=True),
    )


@pytest.mark.asyncio
async def test_same_runner_and_tool_catalog_with_distinct_scopes_and_quota(
    execution: SimpleNamespace,
) -> None:
    from src.plugins.yawn_core.yawn_agent.sandbox.computer_kits import MARK

    state = execution
    state.policy.save_settings(
        state.policy.load_settings().model_copy(update={"private_daily_runs": 1})
    )
    qq = await state.private.execute_computer_tool("run_code", _ARITHMETIC, _USER)
    telegram = await _telegram(state)
    assert qq["stdout"] == telegram["stdout"] == "5"
    assert (
        state.requests[0]["workspace"] == "p100"
        and state.requests[0]["network"] is True
    )
    assert (
        state.requests[1]["workspace"] == "tc-64-64"
        and state.requests[1]["network"] is False
    )
    assert "user_id" not in state.requests[1]["meta"]
    with pytest.raises(state.private.ToolError) as exhausted:
        await _telegram(state)
    assert exhausted.value.code == "quota"
    assert len(state.requests) == 2  # noqa: PLR2004
    assert state.policy.private_usage(_USER)["used"] == 1
    assert state.policy.private_usage_for_scope("tc-64-64")["used"] == 1

    state.receipts.append(
        {"stdout": f'{MARK}{{"ok":true,"result":{{"kind":"text"}}}}{MARK}'}
    )
    kit = await _telegram(
        state,
        scope=_scope(bot=13),
        tool="computer_do",
        args={"capability": "files.type", "args": {"path": "inbox/notes.txt"}},
    )
    assert kit["result"] == {"kind": "text"}
    assert state.requests[-1]["workspace"] == "td-64-64"
    assert state.requests[-1]["network"] is False
    assert 'run("files.type"' in state.requests[-1]["code"]
    for owner in (_scope(native_id="101"), _scope(canonical=101)):
        await _telegram(state, scope=owner)
    assert [request["workspace"] for request in state.requests[-2:]] == [
        "tc-65-64",
        "tc-64-65",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("computer_do", {"capability": "net.status"}),
        ("run_code", {"code": "echo 5", "language": "shell"}),
        ("run_code", {"code": "print(5)", "network": True}),
        ("run_code", {"code": "print(5)", "workspace": "p100"}),
    ],
)
async def test_scope_cannot_request_network_shell_or_another_workspace(
    execution: SimpleNamespace, tool: str, args: dict[str, Any]
) -> None:
    with pytest.raises(execution.private.ToolError) as blocked:
        await _telegram(execution, tool=tool, args=args)
    assert blocked.value.code in {"permission", "invalid_args"}
    assert not execution.paths


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["networked", "unisolated", "legacy", "tcp"])
async def test_old_networked_or_unisolated_runner_is_rejected_before_submission(
    execution: SimpleNamespace, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = execution
    state.policy.save_settings(
        state.policy.load_settings().model_copy(update={"allow_unisolated": True})
    )
    if case == "networked":
        state.health["network"]["attached"] = True
        state.health["isolation"]["network_interfaces"] = ["synthetic"]
    elif case == "unisolated":
        state.health["isolation"]["isolated"] = False
    elif case == "legacy":
        state.health["features"] = []
    else:
        monkeypatch.setenv("AGENT_SANDBOX_URL", "http://mock-runner.invalid")
    with pytest.raises(state.private.ToolError) as denied:
        await _telegram(state)
    assert denied.value.code == "permission"
    assert (
        not state.requests
        and state.policy.private_usage_for_scope("tc-64-64")["used"] == 0
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("decisions", "busy", "attempts", "used"),
    [
        ([False], False, 0, 0),
        ([True, False], False, 0, 0),
        ([True, True, False], False, 1, 1),
        ([True, True, False], True, 1, 0),
    ],
)
async def test_revocation_before_wire_after_wire_and_before_retried_busy_run(
    execution: SimpleNamespace,
    decisions: list[bool],
    *,
    busy: bool,
    attempts: int,
    used: int,
) -> None:
    if busy:
        execution.receipts.append({"status": "busy", **_NO_DATA})
    with pytest.raises(execution.private.ToolError) as denied:
        await _telegram(execution, authorization=AsyncMock(side_effect=decisions))
    assert denied.value.code == "permission"
    assert len(execution.requests) == attempts
    assert execution.policy.private_usage_for_scope("tc-64-64")["used"] == used


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "receipt",
    [
        "timeout",
        {"status": "queued"},
        {"workspace": "p100", "stdout": "another workspace"},
        {"run_id": None},
        {"files": ["unusable result"]},
        {"network": {"allowed": False, "enforced": False}},
        {"exit_code": 3},
    ],
)
async def test_uncertain_receipt_is_never_exposed_retried_or_refunded(
    execution: SimpleNamespace,
    receipt: Any,
) -> None:
    execution.receipts.append(receipt)
    with pytest.raises(execution.private.ToolError) as uncertain:
        await _telegram(execution)
    assert uncertain.value.code == "upstream" and "未自动重试" in str(uncertain.value)
    assert "another workspace" not in str(uncertain.value)
    assert len(execution.requests) == 1
    assert execution.policy.private_usage_for_scope("tc-64-64")["used"] == 1


@pytest.mark.asyncio
async def test_known_rejection_and_runner_disk_limit_remain_distinct(
    execution: SimpleNamespace,
) -> None:
    execution.receipts.append({"status": "rejected", **_NO_DATA})
    with pytest.raises(execution.private.ToolError) as rejected:
        await _telegram(execution)
    assert rejected.value.code == "invalid_args"
    assert execution.policy.private_usage_for_scope("tc-64-64")["used"] == 0
    execution.receipts.append(
        {"status": "disk_limit", "message": "工作区空间已满", **_NO_DATA}
    )
    out = await _telegram(execution)
    assert out["status"] == "disk_limit" and out["ok"] is False
    assert out["note"] == "工作区空间已满"


@pytest.mark.asyncio
@pytest.mark.parametrize("admission", ["read-only", "execute", "revoked"])
async def test_shared_agent_dispatches_only_the_currently_admitted_execution(
    execution: SimpleNamespace, admission: str
) -> None:
    from datetime import datetime, timezone

    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramPrivateTextHistory,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.text_turn import (
        run_telegram_private_text_with_history,
    )

    authorized = True
    receipts: list[dict[str, Any] | None] = []

    async def can_execute() -> bool:
        return authorized

    async def complete(messages: Any, tools: Any, **_kwargs: Any) -> Any:
        nonlocal authorized
        if messages[-1]["role"] == "tool":
            output = json.loads(messages[-1]["content"])
            assert output["ok"] is (admission == "execute")
            if admission == "execute":
                assert output["result"]["stdout"] == "5"
            return ChatCompletionMessage(role="assistant", content="完成")
        use = next(
            tool["function"] for tool in tools if tool["function"]["name"] == "use_tool"
        )
        names = use["parameters"]["properties"]["tool"]["enum"]
        assert "computer_files" in names
        direct = {tool["function"]["name"] for tool in tools}
        if admission == "read-only":
            assert "run_code" not in direct and "computer_do" not in names
            return ChatCompletionMessage(role="assistant", content="只读")
        assert "run_code" in direct and "computer_do" in names
        if admission == "revoked":
            authorized = False
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "original-executor",
                        "type": "function",
                        "function": {
                            "name": "run_code",
                            "arguments": json.dumps(_ARITHMETIC),
                        },
                    }
                ],
            }
        )

    outcome = await run_telegram_private_text_with_history(
        _scope(),
        TelegramPrivateTextHistory(),
        "离线算一下 2+3",
        (),
        now=datetime.now(timezone.utc),
        complete=complete,
        may_use_sandbox=AsyncMock(return_value=True),
        may_execute_sandbox=can_execute if admission != "read-only" else None,
        record_sandbox_receipt=receipts.append,
    )
    assert outcome.text == ("只读" if admission == "read-only" else "完成")
    assert len(execution.requests) == (1 if admission == "execute" else 0)
    if execution.requests:
        (request,) = execution.requests
        assert request["workspace"] == "tc-64-64" and request["network"] is False
        cleared, verified = receipts
        assert cleared is None
        assert verified is not None and verified["run_id"] == "aabbccddaabbccdd"
        assert verified["workspace"] == request["workspace"]
    else:
        assert not receipts


@pytest.mark.asyncio
@pytest.mark.parametrize("slow", [False, True])
async def test_configured_matcher_sends_file_from_original_verified_runner(  # noqa: PLR0915 - ordered real-route run, notice and result
    pilot: Any,
    chat: Any,
    execution: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    *,
    slow: bool,
) -> None:
    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.private import computer as private_computer
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, _text, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    original_request = type(bot.adapter).request
    outbound = []
    notices = []
    notice_received = asyncio.Event()
    original_run = private_computer.SandboxClient.run
    monkeypatch.setenv("AGENT_AI_WAIT_NOTICE_MODE", "text")
    monkeypatch.setenv("AGENT_AI_WAIT_NOTICE_DELAY", "0.01" if slow else "60")

    async def run_with_pause(client: Any, *args: Any, **kwargs: Any) -> Any:
        if slow:
            await asyncio.wait_for(notice_received.wait(), timeout=3)
        return await original_run(client, *args, **kwargs)

    monkeypatch.setattr(private_computer.SandboxClient, "run", run_with_pause)

    artifact = b"5\n"
    artifact_path = "out/result.txt"
    execution.receipts.append(
        {
            "files": [
                {
                    "path": artifact_path,
                    "size": len(artifact),
                    "kind": "text",
                    "created": True,
                }
            ]
        }
    )

    async def wire_send(adapter: Any, request: Any) -> Response:
        if not request.url.path.endswith("/sendDocument"):
            response = await original_request(adapter, request)
            if (
                request.url.path.endswith("/sendMessage")
                and request.json["text"] != "只读"
            ):
                notices.append(request.json)
                notice_received.set()
            return response
        outbound.append(request)
        return Response(
            200,
            content=json.dumps(
                {
                    "ok": True,
                    "result": {
                        "message_id": 42,
                        "date": 1,
                        "chat": {"id": TELEGRAM_ID, "type": "private"},
                    },
                }
            ),
        )

    monkeypatch.setattr(type(bot.adapter), "request", wire_send)
    flag = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_EXECUTION"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": (
            f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
        ),
        "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS": "1",
    }

    async def complete(messages: Any, tools: Any, **_kwargs: Any) -> Any:
        if messages[-1]["role"] == "tool":
            result = json.loads(messages[-1]["content"])
            assert result["ok"]
            scope = execution.requests[-1]["workspace"]
            execution.files[(f"/v1/workspaces/{scope}/file", artifact_path)] = artifact
            return ChatCompletionMessage(
                role="assistant", content=f"[文件:sandbox:{artifact_path}]"
            )
        names = {tool["function"]["name"] for tool in tools}
        if flag not in config:
            assert "run_code" not in names
            return ChatCompletionMessage(role="assistant", content="只读")
        assert "run_code" in names
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "calculator",
                        "type": "function",
                        "function": {
                            "name": "run_code",
                            "arguments": json.dumps(_ARITHMETIC),
                        },
                    }
                ],
            }
        )

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    try:
        await bot.handle_event(Event.parse_event(_update("默认只读")))
        assert not execution.requests
        config[flag] = "1"
        await bot.handle_event(Event.parse_event(_update("用电脑算出结果并发文件")))
    finally:
        matcher.destroy()
    (run,) = execution.requests
    assert run["network"] is False and run["workspace"].startswith("t")
    (sent,) = outbound
    assert sent.data["chat_id"] == str(TELEGRAM_ID)
    assert sent.files[0][1][1] == artifact
    if slow:
        (notice,) = notices
        assert notice["chat_id"] == str(TELEGRAM_ID)
        assert "代码" in notice["text"] or "稍等" in notice["text"]
    else:
        assert not notices


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["sent", "wrong_receipt", "revoked", "delete", "old_runner"],
)
async def test_private_workspace_status_listing_preview_and_binary_retrieval(  # noqa: PLR0915
    pilot: Any, chat: Any, execution: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    from test_telegram_private_reminder_create import _event
    from test_telegram_private_sticker_command import _scope as owner_scope

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    flag = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": (
            f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
        ),
        flag: "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
    }
    scoped = execution.private.telegram_inbox_scope(owner_scope(bot.self_id))
    endpoint = f"/v1/workspaces/{scoped}/file"
    payload = b"\x00\xff\x89YAWN"
    execution.files[(endpoint, "inbox/任意文件.bin")] = payload
    execution.files[(endpoint, "inbox/notes.txt")] = "本人记录".encode()
    execution.files[("/v1/workspaces/p100/file", "inbox/qq-only.txt")] = b"QQ only"

    original_request = type(bot.adapter).request
    outbound = []

    async def native(adapter: Any, request: Any) -> Response:
        if not request.url.path.endswith("/sendDocument"):
            return await original_request(adapter, request)
        outbound.append(request)
        target = TELEGRAM_ID + int(mode == "wrong_receipt")
        return Response(200, content=json.dumps({"ok": True, "result": {
            "message_id": 42, "date": 1,
            "chat": {"id": target, "type": "private"},
        }}))

    monkeypatch.setattr(type(bot.adapter), "request", native)
    model = AsyncMock(side_effect=AssertionError("workspace command must not call AI"))
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=model,
    )
    assert matcher is not None

    # Revocation happens in-flight after the real scoped read, before upload.
    client_read = execution.private.SandboxClient.read_file

    async def read_then_revoke(
        client: Any, workspace: str, path: str, **options: Any,
    ) -> Any:
        data = await client_read(client, workspace, path, **options)
        if mode == "revoked" and path.endswith(".bin"):
            config[flag] = "0"
        return data

    monkeypatch.setattr(execution.private.SandboxClient, "read_file", read_then_revoke)
    try:
        await bot.handle_event(_event("/虚拟电脑 状态", 70))
        assert "可用" in sent[-1]["text"]
        await bot.handle_event(_event("/虚拟电脑 目录", 71))
        assert "任意文件.bin" in sent[-1]["text"] and "qq-only" not in sent[-1]["text"]
        await bot.handle_event(_event("/虚拟电脑 预览 sandbox:inbox/notes.txt", 72))
        assert sent[-1]["text"] == "本人记录"
        prior = list(execution.paths)
        await bot.handle_event(_event("/虚拟电脑 取文件 sandbox:../p100/x.txt", 73))
        assert execution.paths == prior
        request = "/虚拟电脑 取文件 sandbox:inbox/任意文件.bin"
        await bot.handle_event(_event(request, 74))
        if mode in {"delete", "old_runner"}:
            if mode == "delete":
                execution.health["features"].append("delete_file_only")
            await bot.handle_event(
                _event("/虚拟电脑 删除 sandbox:inbox/任意文件.bin", 75)
            )
            assert (endpoint, "inbox/任意文件.bin") in execution.files
            confirmation = sent[-1]["text"].rsplit("发送：", 1)[1]
            invalid = confirmation[:-1] + ("z" if confirmation[-1] != "z" else "y")
            await bot.handle_event(_event(invalid, 76))
            assert "确认无效" in sent[-1]["text"]
            assert not any(method == "DELETE" for method, _ in execution.paths)
            await bot.handle_event(_event(confirmation, 77))
            if mode == "delete":
                assert "已删除" in sent[-1]["text"]
                assert (endpoint, "inbox/任意文件.bin") not in execution.files
            else:
                assert "未删除" in sent[-1]["text"]
                assert (endpoint, "inbox/任意文件.bin") in execution.files
            await bot.handle_event(_event(confirmation, 78))
            assert "确认无效" in sent[-1]["text"]
            mutations = [path for method, path in execution.paths if method == "DELETE"]
            assert mutations == ([endpoint.replace("/file", "/regular-file")]
                                 if mode == "delete" else [])
            assert execution.files[("/v1/workspaces/p100/file", "inbox/qq-only.txt")]
    finally:
        matcher.destroy()
    assert not execution.requests
    model.assert_not_awaited()
    assert len(outbound) == int(mode != "revoked")
    if outbound:
        request, = outbound
        assert request.data["chat_id"] == str(TELEGRAM_ID)
        assert request.files[0][1][1] == payload
    if mode == "wrong_receipt":
        assert "未确认文件送达" in sent[-1]["text"]
