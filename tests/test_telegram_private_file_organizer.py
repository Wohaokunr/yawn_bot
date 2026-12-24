"""Real Telegram private ingress to the QQ runner's original file storage, offline."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx
import nonebot
import pytest
from test_platform_identity import platform
from test_sandbox_runner import _config
from test_telegram_private_computer_execution import execution
from test_telegram_private_reminder_create import _event
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, runtime
from test_telegram_private_transport import TELEGRAM_ID

if TYPE_CHECKING:
    from pathlib import Path

    from sandbox.yawn_sandbox import server as sandbox_server
else:
    # Reuse the very same runner module as _config and the runner fixtures.
    from test_sandbox_runner import sandbox_server

__all__ = ["chat", "execution", "pilot", "platform", "runtime"]

EXEC = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_EXECUTION"
DATA = b"\xff\x00\x89\x00same original bytes"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["all", "changed", "exists", "revoked", "old", "unknown"]
)
async def test_confirmed_scoped_regular_file_organizer(  # noqa: C901, PLR0912, PLR0913, PLR0915, PLR0917
    pilot: Any,
    chat: Any,
    execution: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.sandbox import client as sandbox_client
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": (
            f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
        ),
        "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS": "1",
        EXEC: "1",
    }
    scope = execution.private.telegram_inbox_scope(_scope(bot.self_id))
    runner = sandbox_server.RunnerService(
        _config(tmp_path / "qq"), drop_privileges=False
    )
    src, dest = "inbox/原始 附件.自由后缀", "out/副本.另一后缀"
    runner.write_file(scope, {"path": src}, DATA)
    runner.write_file("p100", {"path": src}, b"other QQ owner")
    if mode != "old":
        execution.health["features"].append("confirmed_file_transfer")
    changes: list[str] = []

    def wire(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/health":
            return httpx.Response(200, json={"data": execution.health})
        parts = request.url.path.strip("/").split("/")
        assert parts[1:3] == ["workspaces", scope]
        assert parts[-1] in {"files", "file", "regular-file-transfer", "mkdir"}
        if request.method == "POST":
            assert parts[-1] in {"regular-file-transfer", "mkdir"}
            changes.append(request.url.path)
        try:
            result = sandbox_server._dispatch(
                runner,
                request.method,
                parts,
                dict(request.url.params),
                request.content,
            )
        except (sandbox_server.ApiError, sandbox_server.WorkspaceError) as exc:
            return httpx.Response(
                getattr(exc, "status", 400),
                json={"error": {"code": exc.code, "message": str(exc)}},
            )
        if isinstance(result, tuple):
            data, mime, kind = result
            return httpx.Response(
                200, content=data, headers={"Content-Type": mime, "X-File-Kind": kind}
            )
        if mode == "unknown":
            result["workspace"] = "p100"
        return httpx.Response(200, json={"data": result})

    def client(_endpoint: Any, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="http://offline.invalid",
            timeout=timeout,
            transport=httpx.MockTransport(wire),
        )

    monkeypatch.setattr(sandbox_client, "_client", client)
    model = AsyncMock(
        side_effect=AssertionError("opaque files are never executed or sent to AI")
    )
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot,
        environ=config,
        complete=model,
    )
    assert matcher is not None
    messages = iter(range(100, 130))

    async def send(text: str) -> str:
        await bot.handle_event(_event(text, next(messages)))
        return str(sent[-1]["text"]) if sent else ""

    def read(path: str, workspace: str = scope) -> bytes:
        return runner.read_file(workspace, {"path": path})[0]

    try:
        if mode == "all":
            runner.write_file(scope, {"path": "out/课程/a.NOTES"}, DATA)
            runner.write_file(scope, {"path": "out/课程旧/b.NOTES"}, DATA)
            runner.write_file(scope, {"path": "out/课程/资料/c.NOTES"}, DATA)
            runner.write_file(scope, {"path": "out/课程/.hidden.NOTES"}, DATA)
            runner.write_file("p100", {"path": "out/课程/qq.NOTES"}, DATA)
            usage = await send("/虚拟电脑 空间")
            assert "5 个文件" in usage and "剩余" in usage and "NOTES" not in usage
            listing = await send("/虚拟电脑 目录 sandbox:out/课程/")
            assert "a.NOTES" in listing
            assert all(name not in listing for name in ("b.", "c.", "qq.", ".hidden"))
            search = await send("/虚拟电脑 搜索 notes")
            assert all(name in search for name in ("a.NOTES", "b.NOTES", "c.NOTES"))
            assert "qq." not in search and ".hidden" not in search
            assert "用法" in await send("/虚拟电脑 目录 sandbox:out/../inbox")
            assert not changes
        start = await send(f"/虚拟电脑 复制 sandbox:{src} -> sandbox:{dest}")
        assert not changes and read(src) == DATA
        if mode == "old":
            assert "不支持安全整理" in start
            return
        assert f"sandbox:{src}" in start and f"sandbox:{dest}" in start
        confirmation = start.rsplit("发送：", 1)[1]
        if mode == "all":
            # Even an independently opted-in account/Bot cannot consume this token.
            from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
                file_organizer as org,
            )

            token = confirmation.rsplit(" ", 1)[1]
            for outsider in (_scope("9000000"), _scope(bot.self_id, TELEGRAM_ID + 1)):
                receipt = AsyncMock(return_value=("41",))
                await org.workspace_transfer(
                    org.CONFIRM,
                    token,
                    outsider,
                    current=AsyncMock(return_value=True),
                    reply=receipt,
                )
                assert receipt.await_args is not None
                assert "确认无效" in receipt.await_args.args[0]
            assert not changes
        if mode == "changed":
            runner.write_file(scope, {"path": src}, b"edited")
        if mode == "exists":
            runner.write_file(scope, {"path": dest}, b"keep")
        if mode == "revoked":
            config[EXEC] = "0"
            await send(confirmation)
            config[EXEC] = "1"
            assert "确认无效" in await send(confirmation)
            assert not changes
            return
        result = await send(confirmation)
        assert len(changes) == 1
        assert read(src, "p100") == b"other QQ owner"
        if mode == "changed":
            assert "已变更" in result and read(src) == b"edited"
        elif mode == "exists":
            assert "未覆盖" in result and read(dest) == b"keep"
        elif mode == "unknown":
            assert "未能确认" in result and read(dest) == DATA
        else:
            assert "已复制" in result and read(src) == read(dest) == DATA
            for action, previous, new in (
                ("移动", src, "out/原件.dat"),
                ("改名", dest, "out/归档.rnd"),
            ):
                preview = await send(
                    f"/虚拟电脑 {action} sandbox:{previous} -> sandbox:{new}"
                )
                assert read(previous) == DATA
                assert f"已{action}" in await send(preview.rsplit("发送：", 1)[1])
                assert read(new) == DATA
                with pytest.raises(sandbox_server.WorkspaceError, match="不存在"):
                    read(previous)
        if mode == "all":
            preview = await send("/虚拟电脑 新建目录 sandbox:out/周报/附件")
            assert "将创建目录" in preview
            assert "目录已就绪" in await send(preview.split("发送：", 1)[1])
            preview = await send(
                "/虚拟电脑 复制 sandbox:out/原件.dat -> sandbox:out/周报/附件/原件.any"
            )
            assert "已复制" in await send(preview.split("发送：", 1)[1])
            assert read("out/周报/附件/原件.any") == DATA
            assert "用法" in await send("/虚拟电脑 新建目录 sandbox:out/../../外部")
            first = "sandbox:out/原件.dat -> sandbox:out/第一份.arc"
            second = "sandbox:out/归档.rnd -> sandbox:out/第二份.rnd"
            requests = f"{first}\n{second}"
            assert "用法" in await send(f"/虚拟电脑 移动 {requests}")
            assert "用法" in await send(f"/虚拟电脑 复制 {first}\n{first}")
            before = len(changes)
            preview = await send(f"/虚拟电脑 复制 {requests}")
            assert "第一份" in preview and "第二份" in preview
            assert "已复制的文件保留" in preview and len(changes) == before
            command = preview.split("发送：", 1)[1]
            result = await send(command)
            assert result.count("已复制到") == 2  # noqa: PLR2004
            assert read("out/第一份.arc") == read("out/第二份.rnd") == DATA
            assert "确认无效" in await send(command)
            requests = (
                "sandbox:out/原件.dat -> sandbox:out/第三份.arc\n"
                "sandbox:out/归档.rnd -> sandbox:out/第四份.rnd\n"
                "sandbox:out/第一份.arc -> sandbox:out/第五份.arc"
            )
            preview = await send(f"/虚拟电脑 复制 {requests}")
            runner.write_file(scope, {"path": "out/归档.rnd"}, b"modified")
            result = await send(preview.split("发送：", 1)[1])
            assert "已复制到 sandbox:out/第三份.arc" in result
            assert (
                "第 2 项" in result and "已变更" in result and "后续项未执行" in result
            )
            assert read("out/第三份.arc") == DATA
            for name in ("out/第四份.rnd", "out/第五份.arc"):
                with pytest.raises(sandbox_server.WorkspaceError, match="不存在"):
                    read(name)
        count = len(changes)
        assert "确认无效" in await send(confirmation)
        assert len(changes) == count
        assert read(src, "p100") == b"other QQ owner"
    finally:
        matcher.destroy()
        model.assert_not_awaited()


def test_workspace_transfer_reuses_original_port_limits(tmp_path: Path) -> None:
    from hashlib import sha256

    runner = sandbox_server.RunnerService(
        _config(tmp_path / "workspace"), drop_privileges=False
    )
    assert "confirmed_file_transfer" in sandbox_server.FEATURES
    workspace = "p129"
    runner.write_file(workspace, {"path": "inbox/example.rnd"}, DATA)
    request = {
        "operation": "copy",
        "source": "inbox/example.rnd",
        "target": "out/new.any",
        "sha256": sha256(DATA).hexdigest(),
        "quota_mb": 1,
    }
    with (
        runner.executor.workspace_lock(workspace),
        pytest.raises(sandbox_server.ApiError, match="正在执行任务"),
    ):
        runner.transfer_regular_file(workspace, request)
    with pytest.raises(sandbox_server.WorkspaceError, match="单个工作区文件"):
        runner.transfer_regular_file(workspace, {**request, "target": "inbox/new.any"})
    runner.make_dir(workspace, {"path": "inbox/folder"})
    with pytest.raises(sandbox_server.WorkspaceError, match="不是普通文件"):
        runner.transfer_regular_file(workspace, {**request, "source": "inbox/folder"})
    paths = {entry["path"] for entry in runner.workspace_files(workspace, {})["items"]}
    assert paths == {"inbox/example.rnd"}
