"""Scoped group labels and workspace reads with a fake offline runner."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import pytest
from test_platform_identity import platform
from test_scoped_private_sticker_search import _row, _seed
from test_telegram_media_upload import _RATE_LIMIT, _message, _success, clock, wire
from test_telegram_private_sticker_command import _PNG, _index

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["clock", "platform", "wire"]


@pytest.fixture
def ports(platform: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        media_computer_ports as media,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        stickers as media_stickers,
    )

    monkeypatch.delenv(media.STICKERS, raising=False)
    monkeypatch.delenv(media.SANDBOX, raising=False)
    monkeypatch.delenv(media.SANDBOX_PYTHON, raising=False)
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        media_stickers.sticker_policy,
        "effective_settings",
        lambda _: media_stickers.sticker_policy.StickerSettings(),
    )
    monkeypatch.setattr(
        media_stickers.sticker_policy,
        "load_settings",
        media_stickers.sticker_policy.StickerSettings,
    )
    settings = media.sandbox_policy.SandboxSettings()
    monkeypatch.setattr(media.sandbox_policy, "load_settings", lambda: settings)
    args = {
        "bot": SimpleNamespace(
            self_id="42", get_chat_member=AsyncMock(side_effect=TimeoutError),
        ),
        "event": SimpleNamespace(
            message_id=14,
            has_protected_content=False,
            chat=SimpleNamespace(id=-901, type="supergroup"),
            sender_chat=None,
            from_=SimpleNamespace(id=17, is_bot=False),
        ),
        "incoming": IncomingMessage(
            sender=platform.ChatIdentity(
                platform.Platform.TELEGRAM, platform.IdentityKind.USER, "17"
            ),
            chat=platform.ChatIdentity(
                platform.Platform.TELEGRAM, platform.IdentityKind.GROUP, "-901"
            ),
            message_id="14",
            text="展示产物",
        ),
        "group_id": -11,
        "user_id": -12,
        "bot_id": -13,
        "allowed": AsyncMock(return_value=True),
    }
    return media, args, SimpleNamespace(group_id=-11, actor_user_id=-12), settings


@pytest.mark.asyncio
async def test_default_off_and_untrusted_room_never_touch_storage(
    ports: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.stickers import library as sticker_library

    media, args, _, _ = ports
    never = Mock(side_effect=AssertionError("do not open a runner or catalog"))
    monkeypatch.setattr(media, "SandboxClient", never)
    monkeypatch.setattr(sticker_library, "agent_files_root", never)
    assert await media.media_computer_bindings(**args) == {}
    monkeypatch.setenv(media.STICKERS, "1")
    monkeypatch.setenv(media.SANDBOX, "1")
    assert await media.media_computer_bindings(**{**args, "group_id": 11}) == {}
    assert (
        await media.media_computer_bindings(
            **{
                **args,
                "incoming": replace(args["incoming"], chat=args["incoming"].sender),
            }
        )
        == {}
    )
    args["event"].from_.id += 1
    assert await media.media_computer_bindings(**args) == {}
    args["allowed"].assert_not_awaited()
    never.assert_not_called()


@pytest.mark.asyncio
async def test_stickers_only_search_approved_labels_in_provisioned_room(
    ports: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.stickers import reactions

    media, args, context, _ = ports
    monkeypatch.setenv(media.STICKERS, "1")
    global_catalog = Mock(side_effect=AssertionError("never read QQ stickers"))
    monkeypatch.setattr(reactions, "available_stickers", global_catalog)
    base = tmp_path / "telegram" / "group_stickers"
    for other in (
        base / "43" / "-901",
        base / "42" / "-902",
        tmp_path / "telegram" / "private_stickers" / "42" / "17" / "-12",
    ):
        _seed(other, [_row("foreign", "挥手")])
    assert await media.media_computer_bindings(**args) == {}
    own = base / "42" / "-901"
    _seed(
        own,
        [
            _row("greeting", "挥手", tags=["开心"], description="not shared"),
            _row("pending", "挥手", status="pending"),
            _row("off", "挥手", enabled=False),
            _row("restricted", "挥手", groups=[-902]),
            _row("retained", "挥手", source="stolen", origin={"via": "private"}),
            _row("private", "挥手", origin={"via": "private"}),
        ],
    )
    found = await media.media_computer_bindings(**args)
    assert set(found) == {"search_reactions"}
    search = found["search_reactions"]
    assert await search.available()
    rows = (await search.execute({"query": "挥手"}, context)).result
    assert rows == [{"reaction_id": "greeting", "name": "挥手", "tags": ["开心"]}]
    assert (await search.execute({"query": "not shared"}, context)).result == []
    args["allowed"].return_value = False
    assert not await search.available()
    with pytest.raises(media.ToolError):
        await search.execute({"query": "挥手"}, context)
    global_catalog.assert_not_called()


def _health() -> dict[str, Any]:
    return {
        "isolation": {
            "isolated": True,
            "transport": "unix",
            "network_interfaces": [],
            "checks": dict.fromkeys(
                (
                    "network_disabled",
                    "privilege_drop",
                    "readonly_root",
                    "no_new_privileges",
                ),
                True,
            ),
        },
        "network": {"attached": False},
        "accepting_runs": True,
        "features": ["network_policy"],
    }


@pytest.mark.asyncio
async def test_only_provisioned_disconnected_room_actor_outputs_are_readable(
    ports: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    media, args, context, settings = ports
    monkeypatch.setenv(media.SANDBOX, "1")
    samples = {"summary.txt": "合计 42"}
    own = media.group_actor_workspace(
        42, -901, 17, bot_key=-13, room_key=-11, actor_key=-12
    )
    for native_bot, room, actor, bot_key, room_key, actor_key in (
        (43, -901, 17, -13, -11, -12),
        (42, -902, 17, -13, -11, -12),
        (42, -901, 18, -13, -11, -12),
        (42, -901, 17, -14, -11, -12),
        (42, -901, 17, -13, -15, -12),
        (42, -901, 17, -13, -11, -16),
    ):
        assert (
            media.group_actor_workspace(
                native_bot,
                room,
                actor,
                bot_key=bot_key,
                room_key=room_key,
                actor_key=actor_key,
            )
            != own
        )

    async def listing(workspace: str, **_: Any) -> dict[str, Any]:
        assert workspace == own
        return {"items": [{"path": path, "kind": "text"} for path in samples]}

    async def reading(workspace: str, path: str, **_: Any) -> tuple[bytes, str, str]:
        assert workspace == own
        return samples[path].encode(), "text/plain", "text"

    runner = SimpleNamespace(
        endpoint=SimpleNamespace(transport_label="tcp"),
        health=AsyncMock(return_value=_health()),
        list_files=AsyncMock(side_effect=listing),
        read_file=AsyncMock(side_effect=reading),
    )
    monkeypatch.setattr(media, "SandboxClient", lambda: runner)
    assert await media.media_computer_bindings(**args) == {}
    runner.health.assert_not_awaited()
    runner.endpoint.transport_label = "unix"
    runner.health.return_value["network"]["attached"] = True
    assert await media.media_computer_bindings(**args) == {}
    runner.list_files.assert_not_awaited()
    runner.health.return_value = _health()
    found = await media.media_computer_bindings(**args)
    assert set(found) == {"sandbox_info", "list_sandbox_files", "read_sandbox_file"}
    assert (await found["sandbox_info"].execute({}, context)).result[
        "execution"
    ] is False
    assert (await found["list_sandbox_files"].execute({}, context)).result["files"][0][
        "ref"
    ] == "sandbox:summary.txt"
    read = found["read_sandbox_file"]
    assert (
        await read.execute({"path": "summary.txt", "workspace": "p17"}, context)
    ).result["content"] == "合计 42"
    with pytest.raises(media.ToolError):
        await read.execute({"path": "../summary.txt"}, context)
    with pytest.raises(media.ToolError):
        await read.execute(
            {"path": "summary.txt"}, SimpleNamespace(group_id=-11, actor_user_id=-14)
        )

    async def revoked(workspace: str, path: str, **_: Any) -> tuple[bytes, str, str]:
        args["allowed"].return_value = False
        return await reading(workspace, path)

    runner.read_file.side_effect = revoked
    with pytest.raises(media.ToolError):
        await read.execute({"path": "summary.txt"}, context)
    args["allowed"].return_value = True
    runner.delete_file = AsyncMock(return_value={"removed": 1})
    deletion = {
        **args,
        "incoming": replace(args["incoming"], text="删除沙箱文件 summary.txt"),
    }
    delete = (await media.media_computer_bindings(**deletion))["delete_sandbox_file"]
    with pytest.raises(media.ToolError):
        await delete.execute({"path": "different.txt"}, context)
    runner.delete_file.assert_not_awaited()
    result = await delete.execute({"path": "sandbox:summary.txt"}, context)
    assert result.result == {"deleted": "sandbox:summary.txt", "files_removed": 1}
    runner.delete_file.assert_awaited_once_with(own, "summary.txt")
    assert "delete_sandbox_file" not in await media.media_computer_bindings(
        **{**deletion, "incoming": replace(deletion["incoming"], forwarded=True)}
    )
    settings.admin_only = True
    assert not await read.available()
    settings.admin_only = False
    samples.clear()
    assert not await read.available()
    assert set(await media.media_computer_bindings(**args)) == {"sandbox_info"}


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["confirmed", "wrong_room", "revoked_retry"])
async def test_exact_requested_sticker_uses_paced_group_receipt(  # noqa: PLR0915
    ports: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: Any, outcome: str
) -> None:
    from nonebot.drivers import Response

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import stickers

    media, args, context, _ = ports
    outbound, calls, replies = wire
    bot = outbound._bot
    args["bot"] = bot
    room_id = args["event"].chat.id
    monkeypatch.setenv(media.STICKERS, "1")
    monkeypatch.setattr(
        type(bot.adapter),
        "allows_group_dialogue",
        lambda _self, candidate, room: candidate is bot and room == room_id,
    )
    members = AsyncMock(return_value=object())
    monkeypatch.setattr(stickers, "current_group_member", members)

    catalog = tmp_path / "telegram" / "group_stickers" / bot.self_id / "-901"
    _index(catalog)
    args["request_text"] = "发表情 挥手"
    args["incoming"] = replace(args["incoming"], text=args["request_text"])
    untrusted = replace(args["incoming"], forwarded=True)
    assert set(
        await media.media_computer_bindings(**{**args, "incoming": untrusted})
    ) == {"search_reactions"}
    args["event"].has_protected_content = True
    assert set(await media.media_computer_bindings(**args)) == {"search_reactions"}
    args["event"].has_protected_content = False
    bindings = await media.media_computer_bindings(**args)
    send = bindings["send_message"]
    schema = send.properties({"segments": {}, "rhythm": {}})
    assert set(schema) == {"segments"}
    assert schema["segments"]["items"]["properties"]["reaction_id"]["enum"] == ["wave"]
    assert send.actions == {"send_group_msg"}
    bad = {"segments": [{"type": "reaction", "reaction_id": "other"}]}
    with pytest.raises(media.ToolError):
        await send.execute(bad, context)
    assert not calls
    want = {"segments": [{"type": "reaction", "reaction_id": "wave"}]}
    if outcome == "revoked_retry":
        members.side_effect = [object(), None]
        replies.append(Response(429, content=_RATE_LIMIT))
    else:
        replies.append(_success(_message(83, -901 if outcome == "confirmed" else -902)))
    if outcome == "confirmed":
        result = await send.execute(want, context)
        assert result.ends_turn and result.result == {
            "message_id": 83,
            "reaction_id": "wave",
        }
        assert (catalog / "delivery-state" / "usage.json").is_file()
    else:
        with pytest.raises(media.ToolError):
            await send.execute(want, context)
        assert not (catalog / "delivery-state" / "usage.json").is_file()
    assert len(calls) == 1
    request = calls[0]
    assert request.url.path.endswith("/sendPhoto")
    assert request.data["chat_id"] == "-901"
    assert request.files == [
        ("upload0_sticker.png", ("upload0_sticker.png", _PNG, None))
    ]
    members.assert_awaited_with(bot, -901, 17)
    assert not await send.available()
    assert not replies


@pytest.mark.asyncio
async def test_group_attachment_metadata_only_from_original_speaker(
    ports: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.platform.message import Attachment, AttachmentKind

    media, args, context, settings = ports
    monkeypatch.setenv(media.SANDBOX, "1")
    settings.enabled = True
    settings.admin_only = False
    monkeypatch.setattr(
        type(settings), "group_open", lambda _, group: group == args["group_id"]
    )
    client = AsyncMock()
    client.list_files.return_value = {"items": []}
    monkeypatch.setattr(media, "SandboxClient", lambda: client)
    monkeypatch.setattr(
        media.sandbox_policy, "require_offline_private_runner", AsyncMock()
    )

    original = replace(
        args["incoming"],
        attachments=(
            Attachment(
                AttachmentKind.DOCUMENT, "raw-file-id", 512, file_name="notes.txt"
            ),
        ),
    )
    args["incoming"] = original
    binding = (await media.media_computer_bindings(**args))["list_chat_attachments"]
    result = (await binding.execute({"limit": 1}, context)).result
    assert result["current_turn"][0]["name"] == "notes.txt"
    assert result["recent"] == [] and "raw-file-id" not in str(result)
    client.read_file.assert_not_called()
    for wrong in (
        replace(original, forwarded=True),
        replace(original, message_id="999"),
    ):
        args["incoming"] = wrong
        assert "list_chat_attachments" not in await media.media_computer_bindings(
            **args
        )
    args["allowed"].return_value = False
    with pytest.raises(media.ToolError, match="不可用"):
        await binding.execute({}, context)


def _quoted_document_event(
    native_id: str, size: int, name: str, *, foreign: bool,
) -> tuple[Any, Any]:
    from test_telegram_group_transport import _group_update

    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.yawn_telegram_media_update import has_native_media, parse_media_update

    raw = _group_update("小助手，导入这份群文件")
    message = raw["message"]
    reply = {key: message[key] for key in ("chat", "date", "from")}
    reply["from"] = dict(reply["from"])
    reply["message_id"] = message["message_id"] - 1
    reply["document"] = {
        "file_id": native_id, "file_unique_id": "stable-file-id",
        "file_name": name, "file_size": size,
    }
    if foreign:
        reply["from"]["id"] += 1
    message["reply_to_message"] = reply
    assert has_native_media(raw)
    event = parse_media_update(raw)
    incoming = incoming_from_telegram(event)
    assert incoming is not None
    return event, incoming


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "stored", "stored_pdf", "stored_script", "stored_unnamed",
        "quoted_archive", "foreign_quote", "missing_guard",
        "oversize", "revoked", "bad_receipt", "bad_size",
    ],
)
async def test_group_inbox_native_document_and_shared_upload(  # noqa: C901, PLR0915 - full boundary contract
    ports: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from src.plugins.yawn_core.platform.message import Attachment, AttachmentKind
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import inbox

    media, args, context, settings = ports
    monkeypatch.setenv(media.SANDBOX, "1")
    settings.enabled = settings.inbox_enabled = True
    settings.admin_only = False
    monkeypatch.setattr(
        type(settings), "group_open", lambda _, group: group == args["group_id"]
    )
    file_name, data = {
        "stored_pdf": ("notes.pdf", b"%PDF-1.7"),
        "stored_script": ("notes.bat", b"plain bytes, not for execution"),
        "stored_unnamed": (None, b"\x00\xff"),
        "quoted_archive": ("notes.zip", b"PK\x03\x04\x00\xff"),
    }.get(case, ("notes.csv", b"list,of,items"))
    success = case in {
        "stored", "stored_pdf", "stored_script", "stored_unnamed", "quoted_archive",
    }
    file_id = "original-native-id"
    size = (21 * 1024 * 1024) if case == "oversize" else len(data)
    if case == "bad_size":
        size += 1
    original = replace(
        args["incoming"],
        text="文件入箱",
        attachments=(
            Attachment(AttachmentKind.DOCUMENT, file_id, size, file_name=file_name),
        ),
    )
    args["incoming"] = original
    quoted = case in {"quoted_archive", "foreign_quote"}
    if quoted:
        args["event"], original = _quoted_document_event(
            file_id, size, file_name or "document.bin", foreign=case == "foreign_quote",
        )
        args["incoming"] = original
        args["request_text"] = "导入这份群文件"
    client = AsyncMock()
    client.list_files.return_value = {"items": []}
    saved_name = {
        "stored_script": "notes.bat.txt", "stored_unnamed": "document.bin",
    }.get(case, file_name)
    path = f"inbox/{saved_name}"
    client.write_file.return_value = {
        "file": {
            "path": "inbox/not-mine" if case == "bad_receipt" else path,
            "size": size,
        }
    }
    monkeypatch.setattr(media, "SandboxClient", lambda: client)
    monkeypatch.setattr(inbox, "SandboxClient", lambda: client)
    health = _health()
    if case != "missing_guard":
        health["features"].append("upload_guard")
    monkeypatch.setattr(
        media.sandbox_policy,
        "require_offline_private_runner",
        AsyncMock(return_value=health),
    )
    monkeypatch.setattr(media.sandbox_policy, "inbox_usage", lambda _: {"bytes": 0})
    usage = Mock()
    monkeypatch.setattr(media.sandbox_policy, "record_inbox_usage", usage)

    async def download(*_args: Any, **_kwargs: Any) -> bytes:
        if case == "revoked":
            args["allowed"].return_value = False
        return data

    fetch = AsyncMock(side_effect=download)
    monkeypatch.setattr(
        inbox, "TelegramFileDownload", lambda _: SimpleNamespace(download=fetch)
    )
    tool = "import_group_file" if quoted else "import_attachments"
    for wrong in (
        replace(original, forwarded=True),
        replace(original, message_id="999"),
        replace(original, text="帮我处理文件"),
    ):
        assert tool not in await media.media_computer_bindings(
            **{**args, "incoming": wrong}
        )
    args["event"].has_protected_content = True
    assert tool not in await media.media_computer_bindings(**args)
    args["event"].has_protected_content = False
    args["event"].edit_date = 1
    assert tool not in await media.media_computer_bindings(**args)
    args["event"].edit_date = None
    bindings = await media.media_computer_bindings(**args)
    if case == "foreign_quote":
        assert tool not in bindings
        fetch.assert_not_awaited()
        return
    binding = bindings[tool]
    tool_args = {"file_id": "quoted-own-document"} if quoted else {}
    if quoted:
        assert binding.properties({"file_id": {}, "name": {}, "busid": {}}).keys() == {
            "file_id",
        }
        with pytest.raises(media.ToolError):
            await binding.execute({"file_id": file_id}, context)
    assert binding.properties({"ids": {}, "path": {}}) == {}
    with pytest.raises(media.ToolError):
        await binding.execute({"ids": ["foreign"]}, context)
    with pytest.raises(media.ToolError):
        await binding.execute(
            tool_args, SimpleNamespace(group_id=-11, actor_user_id=-99),
        )
    fetch.assert_not_awaited()
    if success:
        result = (await binding.execute(tool_args, context)).result
        assert result == {"imported": [{"path": f"sandbox:{path}", "size": size}]}
        usage.assert_called_once_with(-11, files=1, size=size)
    else:
        with pytest.raises(media.ToolError):
            await binding.execute(tool_args, context)
        usage.assert_not_called()

    if success or case in {"bad_receipt", "revoked", "bad_size"}:
        fetch.assert_awaited_once_with(
            file_id, file_name=file_name or "document.bin", size_bytes=size,
        )
    else:
        fetch.assert_not_awaited()
    if success or case == "bad_receipt":
        event = args["event"]
        workspace = media.group_actor_workspace(
            42, event.chat.id, event.from_.id, bot_key=-13, room_key=-11, actor_key=-12
        )
        client.write_file.assert_awaited_once_with(
            workspace, path, data, quota_mb=settings.disk_quota_mb, overwrite=False
        )
    else:
        client.write_file.assert_not_awaited()
    client.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_workspace_exposes_status_without_making_other_tools_available(
    ports: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    media, args, context, settings = ports
    monkeypatch.setenv(media.SANDBOX, "1")
    settings.enabled = True
    settings.admin_only = False
    monkeypatch.setattr(
        type(settings), "group_open", lambda _, group: group == args["group_id"]
    )
    own = media.group_actor_workspace(
        42, -901, 17, bot_key=-13, room_key=-11, actor_key=-12
    )
    runner = SimpleNamespace(
        endpoint=SimpleNamespace(transport_label="unix"),
        health=AsyncMock(return_value=_health()),
        list_files=AsyncMock(return_value={"items": []}),
        write_file=AsyncMock(),
    )
    monkeypatch.setattr(media, "SandboxClient", lambda: runner)
    found = await media.media_computer_bindings(**args)
    assert set(found) == {"sandbox_info"}
    info = found["sandbox_info"]
    assert info.properties({"workspace": {"type": "string"}}) == {}
    with pytest.raises(media.ToolError):
        await info.execute({"workspace": "other"}, context)
    with pytest.raises(media.ToolError):
        await info.execute({}, SimpleNamespace(group_id=-11, actor_user_id=-14))
    result = (await info.execute({}, context)).result
    assert result["available"] and result["read_only"]
    assert not result["execution"] and not result["network"] and result["tools"] == []
    assert own not in str(result)
    runner.list_files.assert_awaited_with(own, limit=1)
    runner.write_file.assert_not_awaited()
    args["allowed"].return_value = False
    assert not await info.available()
    with pytest.raises(media.ToolError):
        await info.execute({}, context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role", ["creator", "administrator", "member", "other", "timeout"],
)
async def test_admin_only_workspace_uses_current_role_in_exact_native_room(
    ports: Any, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    media, args, context, settings = ports
    monkeypatch.setenv(media.SANDBOX, "1")
    settings.admin_only = True
    own = media.group_actor_workspace(
        42, -901, 17, bot_key=-13, room_key=-11, actor_key=-12
    )
    actor = SimpleNamespace(id=18 if role == "other" else 17, is_bot=False)
    status = "administrator" if role == "other" else role
    member = SimpleNamespace(user=actor, status=status)
    lookup = args["bot"].get_chat_member
    if role != "timeout":
        lookup.side_effect = None
        lookup.return_value = member
    runner = SimpleNamespace(
        endpoint=SimpleNamespace(transport_label="unix"),
        health=AsyncMock(return_value=_health()),
        list_files=AsyncMock(return_value={"items": [{"path": "summary.txt"}]}),
        read_file=AsyncMock(return_value=(b"protected", "text/plain", "text")),
        run=AsyncMock(),
    )
    monkeypatch.setattr(media, "SandboxClient", lambda: runner)
    found = await media.media_computer_bindings(**args)
    lookup.assert_awaited_with(chat_id=-901, user_id=17)
    if role not in {"creator", "administrator"}:
        assert found == {}
        runner.health.assert_not_awaited()
        return
    assert set(found) == {"sandbox_info", "list_sandbox_files", "read_sandbox_file"}
    read = found["read_sandbox_file"]
    assert (await read.execute({"path": "summary.txt"}, context)).result["content"] == (
        "protected"
    )

    async def lose_role(*_args: Any, **_kwargs: Any) -> tuple[bytes, str, str]:
        member.status = "member"
        return b"withheld", "text/plain", "text"

    runner.read_file.side_effect = lose_role
    with pytest.raises(media.ToolError):
        await read.execute({"path": "summary.txt"}, context)
    assert runner.read_file.await_args.args == (own, "summary.txt")
    assert not await read.available()
    runner.run.assert_not_awaited()



@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["anonymous", "forwarded", "bot", "event_mismatch"])
async def test_admin_only_sandbox_never_checks_unattributed_requests(
    ports: Any, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    media, args, _, settings = ports
    monkeypatch.setenv(media.SANDBOX, "1")
    settings.admin_only = True
    if kind == "anonymous":
        args["event"].sender_chat = SimpleNamespace(id=-901)
    elif kind == "forwarded":
        args["incoming"] = replace(args["incoming"], forwarded=True)
    elif kind == "bot":
        args["event"].from_.is_bot = True
    else:
        args["event"].message_id += 1
    runner = Mock(side_effect=AssertionError("do not open a runner"))
    monkeypatch.setattr(media, "SandboxClient", runner)
    assert await media.media_computer_bindings(**args) == {}
    args["bot"].get_chat_member.assert_not_awaited()
    runner.assert_not_called()



@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    ["normal", "revoked_before", "revoked_after", "runner_reconnected", "member"],
)
async def test_group_python_shares_qq_run_but_not_its_workspace_or_network(  # noqa: C901, PLR0915
    ports: Any, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from src.plugins.yawn_core.yawn_agent.tools.handlers import sandbox

    media, args, context, settings = ports
    monkeypatch.setenv(media.SANDBOX, "1")
    monkeypatch.setenv(media.SANDBOX_PYTHON, "1")
    settings.group_network = True  # the legacy QQ policy still cannot connect TG
    code = "print(6 * 7)"
    directive = "运行 Python"
    if mode == "normal":
        directive += " 并回传 out/report.csv"
    native = f"{directive}\n```python\n{code}\n```"
    delivered = {"status": "sent", "message_id": 83}
    delivery = AsyncMock(return_value=delivered)
    monkeypatch.setattr(media, "deliver_group_sandbox_output", delivery)
    args["incoming"] = replace(args["incoming"], text=native)
    lookup = args["bot"].get_chat_member
    lookup.side_effect = None
    member = SimpleNamespace(
        status="member" if mode == "member" else "administrator",
        user=SimpleNamespace(id=17, is_bot=False),
    )
    lookup.return_value = member
    health = _health()
    client = SimpleNamespace(
        endpoint=SimpleNamespace(transport_label="unix"),
        health=AsyncMock(return_value=health),
        list_files=AsyncMock(return_value={"items": []}),
    )
    monkeypatch.setattr(media, "SandboxClient", lambda: client)
    reservation = SimpleNamespace(settings=settings, refund=Mock(), waited_seconds=0)

    async def reserve(*_args: Any, **_kwargs: Any) -> Any:
        if mode == "revoked_before":
            member.status = "member"
        if mode == "runner_reconnected":
            health["network"]["attached"] = True
        return reservation

    async def run(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        if mode == "revoked_after":
            member.status = "member"
        return {"status": "ok", "stdout": "42", "duration_ms": 1}

    client.run = AsyncMock(side_effect=run)
    reserve_run = AsyncMock(side_effect=reserve)
    monkeypatch.setattr(sandbox, "reserve_run", reserve_run)
    monkeypatch.setattr(sandbox, "quota_status", lambda *_: {"member_left": 1})
    scoped = media.group_actor_workspace(
        42, -901, 17, bot_key=-13, room_key=-11, actor_key=-12,
    )
    context.ledger = SimpleNamespace(sandbox_runs=0)
    found = await media.media_computer_bindings(**args)
    if mode == "member":
        assert set(found) == {"sandbox_info"}
        reserve_run.assert_not_awaited()
        return
    assert "run_shell" not in found
    binding = found["run_python"]
    assert binding.options["code"] == (code,)
    for invalid in ({"code": "print(0)"}, {"code": code, "network": True}):
        with pytest.raises(media.ToolError):
            await binding.execute(invalid, context)
    reserve_run.assert_not_awaited()
    if mode == "normal":
        receipt = (await binding.execute({"code": code}, context)).result
        assert receipt["stdout"] == "42" and receipt["document"] == delivered
        delivery.assert_awaited_once()
        assert delivery.await_args.kwargs["path"] == "out/report.csv"
        assert delivery.await_args.kwargs["workspace"] == scoped
        with pytest.raises(media.ToolError):
            await binding.execute({"code": code}, context)
    else:
        with pytest.raises(media.ToolError):
            await binding.execute({"code": code}, context)
    lookup.assert_awaited_with(chat_id=-901, user_id=17)
    reserve_run.assert_awaited_once_with(
        -11, -12, actor_is_admin=True, skip_cooldown=False,
    )
    if mode in {"revoked_before", "runner_reconnected"}:
        client.run.assert_not_awaited()
        reservation.refund.assert_called_once()
        assert context.ledger.sandbox_runs == 0
    else:
        client.run.assert_awaited_once()
        assert client.run.await_args.args == (scoped, code)
        assert client.run.await_args.kwargs["network"] is False
        assert client.run.await_args.kwargs["language"] == "python"
        assert context.ledger.sandbox_runs == 1
        reservation.refund.assert_not_called()



@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    ["sent", "old_file", "revoked", "wrong_room", "non_document",
     "caption", "caption_mismatch"],
)
async def test_group_sandbox_returns_only_current_run_named_output(
    ports: Any, wire: Any, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    media, args, _, _ = ports
    outbound, calls, replies = wire
    bot = outbound._bot
    room = args["event"].chat.id
    monkeypatch.setattr(
        type(bot.adapter), "allows_group_dialogue",
        lambda _self, candidate, chat: candidate is bot and chat == room,
    )
    path = "out/report.csv"
    body = b"item,total\nbooks,42\n"
    current = AsyncMock(return_value=True)

    async def read(scope: str, file_path: str, **_kwargs: Any) -> Any:
        assert (scope, file_path) == ("scoped-test", path)
        if mode == "revoked":
            current.return_value = False
        return body, "text/csv", "table"

    reader = AsyncMock(side_effect=read)
    message_id = 83
    caption = "本群当前成员：12 人" if mode.startswith("caption") else ""
    if mode in {"sent", "wrong_room", "non_document"} or caption:
        reply_room = room - 1 if mode == "wrong_room" else room
        envelope = _message(message_id, reply_room)
        envelope["from"] = {"is_bot": True, "id": int(bot.self_id)}
        if mode != "non_document":
            envelope["document"] = {"file_id": "file-verified"}
        if caption:
            envelope["caption"] = "不一致" if mode == "caption_mismatch" else caption
        replies.append(_success(envelope))
    result = await media.deliver_group_sandbox_output(
        bot, room=room, client=SimpleNamespace(read_file=reader),
        workspace="scoped-test", path=path,
        output={"ok": True, "files": [
            {"ref": "sandbox:out/other.csv", "new": True},
            {"ref": f"sandbox:{path}", "new": mode != "old_file"},
        ]},
        current=current, caption=caption,
    )
    expected = {
        "sent": "sent", "caption": "sent",
        "wrong_room": "unconfirmed", "caption_mismatch": "unconfirmed",
        "non_document": "unconfirmed",
    }
    assert result["status"] == expected.get(mode, "not_sent")
    if mode == "old_file":
        reader.assert_not_awaited()
    if mode in {"old_file", "revoked"}:
        assert not calls
    else:
        (request,) = calls
        assert request.url.path.endswith("/sendDocument")
        assert request.data["chat_id"] == str(room)
        assert request.files == [
            ("upload0_report.csv", ("upload0_report.csv", body, None)),
        ]
        if caption:
            assert request.data["caption"] == caption
    assert (result.get("message_id") == message_id) is (mode in {"sent", "caption"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    ["sent", "excel", "pdf", "pdf_immediate", "revoked", "disabled", "wrong_result"],
)
async def test_group_scheduled_kit_uses_qq_runner_and_the_same_workspace(  # noqa: PLR0915
    ports: Any, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.schedule_wake import (
        TELEGRAM_GROUP_SCHEDULE_FILES,
    )
    from src.plugins.yawn_core.yawn_agent.sandbox.computer_kits import MARK
    from src.plugins.yawn_core.yawn_agent.tools.handlers import sandbox

    media, args, context, settings = ports
    bot = args["bot"]
    monkeypatch.setenv(media.SANDBOX, "1")
    monkeypatch.setenv(media.SANDBOX_FILE_PROPOSALS, "1")
    monkeypatch.setenv(
        TELEGRAM_GROUP_SCHEDULE_FILES, "0" if mode == "disabled" else "1",
    )
    room = -901
    context.ledger = SimpleNamespace(sandbox_runs=0)
    reservation = SimpleNamespace(settings=settings, refund=Mock(), waited_seconds=0)
    reserve = AsyncMock(return_value=reservation)
    monkeypatch.setattr(sandbox, "reserve_run", reserve)
    monkeypatch.setattr(sandbox, "quota_status", lambda *_: {"member_left": 1})
    current = AsyncMock(return_value=True)
    capability = "doc.xlsx_to_csv" if mode == "excel" else "doc.csv_to_xlsx"
    source_file = "inbox/a.xlsx" if mode == "excel" else "inbox/a.csv"
    suffix = "csv" if mode == "excel" else "xlsx"
    pages = ""
    if mode.startswith("pdf"):
        capability, source_file, suffix = "pdf.extract_pages", "inbox/a.pdf", "pdf"
        pages = ',"pages":"1-3,5"'
    label = "confirmed" if mode == "pdf_immediate" else "scheduled"
    target = f"out/{label}-0123456789abcdef.{suffix}"
    result = {
        "status": "ok", "stdout": f'{MARK}{{"ok":true}}{MARK}', "duration_ms": 1,
        "files": [{
            "path": "out/old.xlsx" if mode == "wrong_result" else target,
            "created": True,
        }],
    }

    async def run(*_args: Any, **_kwargs: Any) -> Any:
        if mode == "revoked":
            current.return_value = False
        return result

    client = SimpleNamespace(
        endpoint=SimpleNamespace(transport_label="unix"),
        health=AsyncMock(return_value=_health()),
        run=AsyncMock(side_effect=run),
    )
    monkeypatch.setattr("secrets.token_hex", lambda _: "0123456789abcdef")
    monkeypatch.setattr(media, "SandboxClient", lambda: client)

    async def deliver(_bot: Any, **kwargs: Any) -> dict[str, str]:
        assert kwargs["room"] == room and await kwargs["current"]()
        assert kwargs["path"] == target
        rows = kwargs["output"]["files"]
        assert rows[0]["ref"] == f"sandbox:{target}"
        return {"status": "sent"}

    # Use the real proof check for an unrelated result (no runner read/send).
    delivery = AsyncMock(side_effect=deliver)
    if mode != "wrong_result":
        monkeypatch.setattr(media, "deliver_group_sandbox_output", delivery)
    received = await media.run_group_file_kit(
        bot, room=room, actor=17, bot_key=-13, context=context,
        source=(
            f'{{"capability":"{capability}",'
            f'"args":{{"path":"sandbox:{source_file}"{pages}}}}}'
        ),
        current=current, scheduled=mode != "pdf_immediate",
    )
    assert received == {
        "sent": "sent", "excel": "sent", "revoked": "disabled", "disabled": "disabled",
        "wrong_result": "not_sent", "pdf": "sent", "pdf_immediate": "sent",
    }[mode]
    assert client.run.await_count == int(mode != "disabled")
    assert delivery.await_count == int(
        mode in {"sent", "excel", "pdf", "pdf_immediate"}
    )
    if client.run.await_count:
        scope, code = client.run.await_args.args
        assert scope == media.group_actor_workspace(
            42, -901, 17, bot_key=-13, room_key=-11, actor_key=-12,
        )
        assert capability in code and source_file in code and target in code
        if pages:
            assert "1-3,5" in code
        assert client.run.await_args.kwargs["network"] is False
        reserve.assert_awaited_once_with(
            -11, -12, actor_is_admin=True, skip_cooldown=False,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["saved", "foreign", "member", "revoked"])
async def test_group_collection_reuses_intake_for_explicit_own_photo(  # noqa: PLR0915 - wire and scope cases
    ports: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    wire: Any,
) -> None:
    from test_telegram_group_transport import _group_update

    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        sticker_intake as intake,
    )
    from src.yawn_telegram_media_update import has_native_media, parse_media_update

    media, args, _, _ = ports
    raw = _group_update("收藏表情 眨眼")
    message = raw["message"]
    reply = {key: message[key] for key in ("chat", "date", "from")}
    reply["from"] = dict(reply["from"])
    reply["message_id"] = message["message_id"] - 1
    reply["photo"] = [
        {
            "file_id": "my-photo",
            "file_unique_id": "unique",
            "file_size": len(_PNG),
            "width": 16,
            "height": 16,
        }
    ]
    if case == "foreign":
        reply["from"]["id"] += 1
    message["reply_to_message"] = reply
    assert has_native_media(raw)
    event = parse_media_update(raw)
    incoming = incoming_from_telegram(event)
    assert incoming is not None
    bot = wire[0]._bot
    args.update(event=event, incoming=incoming, bot=bot)
    actor = message["from"]["id"]
    catalog = intake._root(int(bot.self_id), event.chat.id)
    assert catalog.is_relative_to(tmp_path)
    _seed(catalog, [])
    monkeypatch.setenv(media.STICKERS, "1")
    members = AsyncMock(
        return_value=SimpleNamespace(
            status="member" if case == "member" else "administrator",
            user=SimpleNamespace(id=actor, is_bot=False),
        )
    )
    monkeypatch.setattr(intake, "current_group_member", members)

    async def load(*_args: object, **_kwargs: object) -> bytes:
        if case == "revoked":
            members.return_value = None
        return _PNG

    download = AsyncMock(side_effect=load)
    monkeypatch.setattr(
        intake, "TelegramFileDownload", lambda _: SimpleNamespace(download=download)
    )
    bindings = await media.media_computer_bindings(**args)
    if case in {"foreign", "member"}:
        assert "save_sticker" not in bindings
        download.assert_not_awaited()
        return
    assert "save_sticker" in bindings
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.reader import (
        telegram_group_reader,
    )
    from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext
    from src.plugins.yawn_core.yawn_agent.tools.executor import execute_tool_with_meta

    reader = telegram_group_reader(
        args["bot"],
        event.chat.id,
        args["group_id"],
        args["allowed"],
        session_factory=Mock(side_effect=AssertionError("no QQ database")),
    )
    context = ToolExecutionContext(
        bot=None,
        session=SimpleNamespace(
            scalar=AsyncMock(return_value=args["user_id"]),
            rollback=AsyncMock(), add=Mock(), flush=AsyncMock(),
        ),
        capabilities=BotGroupCapabilities(
            role="admin", can_manage=False, actions=frozenset()
        ),
        group_id=args["group_id"],
        actor_user_id=args["user_id"],
        native_group_reader=replace(
            reader,
            basic_reads=False,
            bindings=bindings,
            actor_scope=(args["group_id"], args["user_id"]),
        ),
    )
    denied = await execute_tool_with_meta(
        "save_sticker", {"name": "替换"}, context=context
    )
    assert not denied.payload["ok"]
    download.assert_not_awaited()
    result = await execute_tool_with_meta(
        "save_sticker", {"name": "眨眼"}, context=context
    )
    download.assert_awaited_once_with(
        "my-photo", file_name="sticker", size_bytes=len(_PNG)
    )
    if case == "revoked":
        assert not result.payload["ok"]
        assert not list(catalog.glob("*.png"))
    else:
        assert result.payload["result"]["created"]
        assert (await media.media_computer_bindings(**args)).keys() >= {
            "search_reactions"
        }
        assert len(list(catalog.glob("*.png"))) == 1
