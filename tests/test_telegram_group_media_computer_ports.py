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
    from src.plugins.yawn_core.yawn_agent import (
        telegram_group_media_computer_ports as media,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_group_stickers as media_stickers,
    )

    monkeypatch.delenv(media.STICKERS, raising=False)
    monkeypatch.delenv(media.SANDBOX, raising=False)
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
        "bot": SimpleNamespace(self_id="42"),
        "event": SimpleNamespace(
            message_id=14,
            has_protected_content=False,
            chat=SimpleNamespace(id=-901, type="supergroup"),
            from_=SimpleNamespace(id=17),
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
    from src.plugins.yawn_core.yawn_agent import sticker_library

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
    from src.plugins.yawn_core.yawn_agent import reactions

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
    assert await media.media_computer_bindings(**args) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["confirmed", "wrong_room", "revoked_retry"])
async def test_exact_requested_sticker_uses_paced_group_receipt(  # noqa: PLR0915
    ports: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: Any, outcome: str
) -> None:
    from nonebot.drivers import Response

    from src.plugins.yawn_core.yawn_agent import telegram_group_stickers as stickers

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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["stored", "missing_guard", "oversize", "revoked", "bad_receipt"]
)
async def test_group_inbox_native_document_and_shared_upload(  # noqa: PLR0915 - full boundary contract
    ports: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from src.plugins.yawn_core.platform.message import Attachment, AttachmentKind
    from src.plugins.yawn_core.yawn_agent import telegram_group_inbox as inbox

    media, args, context, settings = ports
    monkeypatch.setenv(media.SANDBOX, "1")
    settings.enabled = settings.inbox_enabled = True
    settings.admin_only = False
    monkeypatch.setattr(
        type(settings), "group_open", lambda _, group: group == args["group_id"]
    )
    data = b"list,of,items"
    file_id = "original-native-id"
    size = (21 * 1024 * 1024) if case == "oversize" else len(data)
    original = replace(
        args["incoming"],
        text="文件入箱",
        attachments=(
            Attachment(AttachmentKind.DOCUMENT, file_id, size, file_name="notes.csv"),
        ),
    )
    args["incoming"] = original
    client = AsyncMock()
    client.list_files.return_value = {"items": []}
    path = "inbox/notes.csv"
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
    for wrong in (
        replace(original, forwarded=True),
        replace(original, message_id="999"),
        replace(original, text="帮我处理文件"),
    ):
        assert "import_attachments" not in await media.media_computer_bindings(
            **{**args, "incoming": wrong}
        )
    args["event"].has_protected_content = True
    assert "import_attachments" not in await media.media_computer_bindings(**args)
    args["event"].has_protected_content = False
    binding = (await media.media_computer_bindings(**args))["import_attachments"]
    assert binding.properties({"ids": {}, "path": {}}) == {}
    with pytest.raises(media.ToolError):
        await binding.execute({"ids": ["foreign"]}, context)
    with pytest.raises(media.ToolError):
        await binding.execute({}, SimpleNamespace(group_id=-11, actor_user_id=-99))
    fetch.assert_not_awaited()
    if case == "stored":
        result = (await binding.execute({}, context)).result
        assert result == {"imported": [{"path": f"sandbox:{path}", "size": size}]}
        usage.assert_called_once_with(-11, files=1, size=size)
    else:
        with pytest.raises(media.ToolError):
            await binding.execute({}, context)
        usage.assert_not_called()

    if case in {"stored", "bad_receipt", "revoked"}:
        fetch.assert_awaited_once_with(file_id, file_name="notes.csv", size_bytes=size)
    else:
        fetch.assert_not_awaited()
    if case in {"stored", "bad_receipt"}:
        workspace = media.group_actor_workspace(
            42, -901, 17, bot_key=-13, room_key=-11, actor_key=-12
        )
        client.write_file.assert_awaited_once_with(
            workspace, path, data, quota_mb=settings.disk_quota_mb, overwrite=False
        )
    else:
        client.write_file.assert_not_awaited()
    client.run.assert_not_awaited()
