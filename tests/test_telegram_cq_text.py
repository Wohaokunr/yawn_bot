"""Explicit legacy formatting is local, lossy and never resolves QQ identities."""

from typing import Any

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from test_telegram_markdown_outbound import _reply, platform, runtime, wire

__all__ = ["platform", "runtime", "wire"]


@pytest.mark.usefixtures("platform")
def test_structured_segments_do_not_project_foreign_identity_or_payload() -> None:
    from src.plugins.yawn_core.platform.telegram_cq import telegram_cq_plain_text

    segments = Message(
        [
            MessageSegment.text("你好 "),
            MessageSegment("at", {"qq": "123456", "name": "@foreignuser"}),
            MessageSegment.text(" "),
            MessageSegment.at("all"),
            MessageSegment("image", {"file": "https://test.invalid/secret.png"}),
            MessageSegment("json", {"data": '{"token":"private"}'}),
            MessageSegment.text(" [CQ:at,qq=42]"),  # An intentional text segment.
        ]
    )
    assert telegram_cq_plain_text(segments) == (
        "你好 [提及成员] [提及全体成员][图片][不支持的消息段] [CQ:at,qq=42]"
    )
    assert segments[1].data["qq"] == "123456"


def test_explicit_cq_uses_v11_escape_rules(platform: Any) -> None:  # noqa: ARG001
    from src.plugins.yawn_core.platform.telegram_cq import telegram_cq_plain_text

    source = "字&#91;CQ:at,qq=007&#93; &amp; [CQ:at,qq=321][CQ:reply,id=42]"
    assert telegram_cq_plain_text(source) == "字[CQ:at,qq=007] & [提及成员][引用]"
    with pytest.raises(ValueError, match="长度上限"):
        telegram_cq_plain_text("文" * 65_537)


@pytest.mark.asyncio
async def test_only_explicit_private_legacy_replies_are_projected_and_paced(
    wire: Any,
) -> None:
    sender, seen = wire
    text = "🦊" * 2048
    source = text + "[CQ:at,qq=42]"
    target = _reply("unused").target
    assert await sender.send_private_cq_text(target, source) == ("1", "2")
    assert [r["text"] for r in seen] == [text, "[提及成员]"]
    assert all("parse_mode" not in r and "entities" not in r for r in seen)
    assert seen[1]["time"] == seen[0]["time"] + 1
    original = "[CQ:at,qq=42]"
    assert await sender.send_text(_reply(original)) == "3"
    assert seen[-1]["text"] == original


@pytest.mark.asyncio
async def test_rejects_non_private_target_and_skips_whitespace(wire: Any) -> None:
    sender, seen = wire
    for target in (
        _reply("text", platform_name="qq").target,
        _reply("text", ident=-42).target,
    ):
        with pytest.raises(ValueError):
            await sender.send_private_cq_text(target, "[CQ:at,qq=all]")
    assert await sender.send_private_cq_text(_reply("text").target, " \n ") == ()
    assert not seen
