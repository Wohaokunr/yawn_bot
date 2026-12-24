"""Authenticated owner CRUD, local-only intake and sender-bound native reactions."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.telegram.event import Event, GroupMessageEvent
from test_scoped_private_sticker_search import _row, _seed
from test_telegram_group_media_computer_ports import clock, platform, ports, wire
from test_telegram_group_transport import GROUP_ID, _group_update
from test_telegram_media_upload import _success
from test_telegram_private_sticker_command import _PNG

__all__ = ["clock", "platform", "ports", "wire"]


def _bind(ports: Any, wire: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        sticker_intake as intake,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        sticker_owner as owner,
    )
    from src.plugins.yawn_core.yawn_agent.stickers import (
        policy as sticker_policy,
    )
    from src.plugins.yawn_core.yawn_agent.stickers import (
        self_service as sticker_self_service,
    )
    from src.yawn_telegram_media_update import parse_media_update

    media, args, ctx, _ = ports
    bot = wire[0]._bot
    monkeypatch.setenv(media.STICKERS, "1")
    monkeypatch.setattr(
        type(bot.adapter),
        "allows_group_dialogue",
        lambda _self, b, room: b is bot and room == GROUP_ID,
    )
    member = AsyncMock(
        return_value=SimpleNamespace(
            status="administrator", user=SimpleNamespace(is_bot=False)
        )
    )
    monkeypatch.setattr(owner, "current_group_member", member)
    monkeypatch.setattr(intake, "current_group_member", member)
    monkeypatch.setattr(
        sticker_self_service, "load_settings", sticker_policy.StickerSettings
    )
    monkeypatch.setattr(
        sticker_policy,
        "effective_settings",
        lambda _: sticker_policy.StickerSettings(steal_photos=True),
    )
    catalog = intake._root(int(bot.self_id), GROUP_ID)
    _seed(
        catalog,
        [
            _row(
                "old",
                "无主旧图",
                source="member",
                origin={"via": "telegram_group_collect"},
            )
        ],
    )

    async def bindings(
        text: str, *, foreign: bool = False, photo: bool = False, other: bool = False
    ) -> dict[str, Any]:
        raw = _group_update(text)
        m = raw["message"]
        m["message_id"] = 35
        if "引用" in text or photo:
            quoted = _group_update("旧消息")["message"]
            quoted["message_id"] = 32
            if foreign:
                quoted["from"]["id"] += 1
            if photo:
                quoted.pop("text")
                quoted["photo"] = [
                    {
                        "file_id": "id",
                        "file_unique_id": "u",
                        "file_size": len(_PNG),
                        "width": 16,
                        "height": 16,
                    }
                ]
            m["reply_to_message"] = quoted
        event = parse_media_update(raw) if photo else Event.parse_event(raw)
        assert isinstance(event, GroupMessageEvent)
        return await media.media_computer_bindings(
            **{
                **args,
                "event": event,
                "bot": bot,
                "incoming": incoming_from_telegram(event),
                "user_id": -22 if other else args["user_id"],
            }
        )

    return bindings, ctx, member, catalog


@pytest.mark.asyncio
async def test_only_own_group_stickers_uses_original_service(
    ports: Any, wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        sticker_intake as intake,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    bindings, ctx, member, catalog = _bind(ports, wire, monkeypatch)
    download = AsyncMock(return_value=_PNG)
    monkeypatch.setattr(
        intake, "TelegramFileDownload", lambda _: SimpleNamespace(download=download)
    )

    async def manage(text: str, action: str, **fields: str) -> dict[str, Any]:
        port = (await bindings("本群" + text))["my_stickers"]
        result = await port.execute({"action": action, **fields}, ctx)
        assert not await port.available()
        return result.result

    assert (await manage("查看我的表情", "list"))["count"] == 0
    with pytest.raises(ToolError):
        await manage("删除我的表情：无主旧图", "remove", name="无主旧图")
    assert (await manage("开启我的表情保护", "protect"))["protected"]
    assert "save_sticker" not in await bindings("收藏表情 新图", photo=True)
    download.assert_not_awaited()
    assert not (await manage("关闭我的表情保护", "unprotect"))["protected"]
    assert "steal_sticker" not in await bindings(
        "同意收藏表情 新图", photo=True, foreign=True
    )
    steal = (await bindings("同意收藏表情 新图", photo=True))["steal_sticker"]
    collected = await steal.execute({"name": "新图"}, ctx)
    assert collected.result["created"]
    download.assert_awaited_once()
    assert (await manage("查看我的表情", "list"))["count"] == 1
    other = (await bindings("本群查看我的表情", other=True))["my_stickers"]
    assert (
        await other.execute(
            {"action": "list"},
            SimpleNamespace(group_id=ctx.group_id, actor_user_id=-22),
        )
    ).result["count"] == 0
    assert (
        await manage(
            "重命名我的表情：新图|改名", "rename", name="新图", new_name="改名"
        )
    )["renamed"]
    assert (await manage("删除我的表情：改名", "remove", name="改名"))["removed"]
    assert [
        item.name
        for item in intake.sticker_library.read_scoped_private_stickers(catalog)
    ] == ["无主旧图"]
    member.return_value = None
    with pytest.raises(ToolError):
        await manage("查看我的表情", "list")


@pytest.mark.asyncio
async def test_tg_reaction_binds_literal_emoji_and_exact_actor_receipt(
    ports: Any, wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    bindings, ctx, _, _ = _bind(ports, wire, monkeypatch)
    _, calls, replies = wire
    assert "react_to_message" not in await bindings(
        "给我引用的消息回应：👍", foreign=True
    )
    port = (await bindings("给我这条消息回应：👍"))["react_to_message"]
    with pytest.raises(ToolError):
        await port.execute({"message_id": 89, "emoji_id": str(ord("👍"))}, ctx)
    assert not calls
    replies.append(_success(result=True))
    result = await port.execute({"message_id": 35, "emoji_id": str(ord("👍"))}, ctx)
    assert result.result["confirmed"]
    assert calls[-1].url.path.endswith("/setMessageReaction")
    assert json.loads(calls[-1].json["reaction"]) == [{"type": "emoji", "emoji": "👍"}]
    remove = (await bindings("撤销我引用消息的回应"))["react_to_message"]
    replies.append(_success(result=True))
    assert (
        await remove.execute({"message_id": 32, "emoji_id": "0", "remove": True}, ctx)
    ).result["removed"]
    assert json.loads(calls[-1].json["reaction"]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prefix", "name"), [("", "save_sticker"), ("同意", "steal_sticker")]
)
async def test_group_labels_bound_to_actual_owner_request(
    ports: Any, wire: Any, monkeypatch: pytest.MonkeyPatch, prefix: str, name: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        sticker_intake as intake,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    bindings, ctx, _, catalog = _bind(ports, wire, monkeypatch)
    download = AsyncMock(return_value=_PNG)
    monkeypatch.setattr(
        intake, "TelegramFileDownload", lambda _: SimpleNamespace(download=download)
    )
    request = prefix + "收藏表情 新图 | 开心 问候 | 见面时"
    assert name not in await bindings(request, photo=True, foreign=True)
    port = (await bindings(request, photo=True))[name]
    fields = {"name": "新图", "tags": ["开心", "问候"], "description": "见面时"}
    with pytest.raises(ToolError):
        await port.execute({**fields, "tags": ["擅改"]}, ctx)
    download.assert_not_awaited()
    assert (await port.execute(fields, ctx)).result["created"]
    download.assert_awaited_once()
    item = intake.sticker_library.read_scoped_private_stickers(catalog)[-1]
    assert item.tags == ("开心", "问候") and item.description == "见面时"


@pytest.mark.asyncio
async def test_owner_admin_vision_is_explicit_scoped_and_pending(
    ports: Any, wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        sticker_intake as intake,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_intake as shared,
    )
    from src.plugins.yawn_core.yawn_agent.stickers import labeler as sticker_labeler
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    bindings, ctx, member, catalog = _bind(ports, wire, monkeypatch)
    request = "识图并收藏表情 自动命名"
    download = AsyncMock(return_value=_PNG)
    identify = AsyncMock(
        return_value=sticker_labeler.StickerLabel(
            ok=True,
            name="眼睛亮了",
            tags=("惊喜",),
            description="见到朋友时",
        )
    )
    monkeypatch.setattr(intake, "vision_ready", lambda: True)
    monkeypatch.setattr(shared, "label_image", identify)
    monkeypatch.setattr(
        intake, "TelegramFileDownload", lambda _: SimpleNamespace(download=download)
    )
    assert "save_sticker" not in await bindings(request, photo=True)
    monkeypatch.setenv(intake.VISION, "1")
    assert "save_sticker" not in await bindings(request, photo=True, foreign=True)
    port = (await bindings(request, photo=True))["save_sticker"]
    with pytest.raises(ToolError):
        await port.execute({"name": "改名"}, ctx)
    identify.assert_not_awaited()
    download.assert_not_awaited()
    # The shared one-pixel fixture is smaller than QQ's default minimum.
    with pytest.raises(ToolError):
        await port.execute({"name": "自动命名"}, ctx)
    identify.assert_not_awaited()
    monkeypatch.setattr(
        intake.sticker_policy, "effective_settings",
        lambda _: intake.sticker_policy.StickerSettings(steal_min_side=1),
    )
    port = (await bindings(request, photo=True))["save_sticker"]
    output = (await port.execute({"name": "自动命名"}, ctx)).result
    assert output["pending"] and output["name"] == "眼睛亮了"
    assert identify.await_args is not None
    assert (
        identify.await_args.args == (_PNG,) and identify.await_args.kwargs["ephemeral"]
    )
    assert not any(
        s.name == "眼睛亮了"
        for s in intake.sticker_library.read_scoped_private_stickers(catalog)
    )
    review = output["review"]
    code = {"id": review.split()[-1]}
    other = (await bindings(review, other=True))["save_sticker"]
    with pytest.raises((ToolError, PermissionError)):
        await other.execute(code, ctx)
    approve = (await bindings(review))["save_sticker"]
    member.return_value.status = "member"
    with pytest.raises(ToolError):
        await approve.execute(code, ctx)
    member.return_value.status = "administrator"
    assert (await approve.execute(code, ctx)).result["approved"]
    assert any(
        s.name == "眼睛亮了"
        for s in intake.sticker_library.read_scoped_private_stickers(catalog)
    )
    assert identify.await_count == 1
