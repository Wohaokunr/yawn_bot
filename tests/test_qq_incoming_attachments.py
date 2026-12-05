"""OneBot 消息段只保留平台无关的入站元数据。"""

from __future__ import annotations

from typing import Any

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from test_platform_identity import platform

__all__ = ["platform"]


def test_native_segments_project_only_top_level_metadata(platform: Any) -> None:
    segments = Message(
        [
            MessageSegment("image", {"file": "AA11.image", "url": "https://private"}),
            MessageSegment("record", {"file": "audio.amr", "mime_type": "audio/amr"}),
            MessageSegment("video", {"file": "clip.mp4", "file_size": "0"}),
            MessageSegment("file", {"file_id": "id-1", "name": "讲义.pdf", "size": 2}),
            MessageSegment("reply", {"id": "-7"}),
            MessageSegment("at", {"qq": "all"}),
            MessageSegment("at", {"qq": 300}),
            MessageSegment("at", {"qq": "300"}),
            MessageSegment("at", {"qq": "100"}),
            MessageSegment("forward", {"id": "forward-id-not-projected"}),
        ]
    )
    result = platform.incoming_from_qq(
        user_id=100, group_id=200, message_id=-42, text="原始文字", segments=segments
    )
    assert result.text == "原始文字"
    assert result.message_id == "-42"
    assert result.reply_to_message_id == "-7"
    assert result.forwarded is True
    assert result.mention_user_ids == ("300", "100")
    assert [
        (item.kind.name, item.file_id, item.mime_type, item.file_name, item.size_bytes)
        for item in result.attachments
    ] == [
        ("PHOTO", "AA11.image", None, None, None),
        ("VOICE", "audio.amr", "audio/amr", None, None),
        ("VIDEO", "clip.mp4", None, None, 0),
        ("DOCUMENT", "id-1", None, "讲义.pdf", 2),
    ]
    assert "https://private" not in repr(result)
    assert "forward-id-not-projected" not in repr(result)


@pytest.mark.parametrize(
    "file",
    [
        "https://example.test/a",
        "file:///tmp/a.png",
        "base64://YWJj",
        "data:image/png;base64,YWJj",
        "/tmp/private.png",
        r"C:\private\a.png",
        "../private.png",
        "bad\nhandle",
        "",
        None,
    ],
)
def test_unsafe_or_missing_handles_are_skipped(platform: Any, file: object) -> None:
    result = platform.incoming_from_qq(
        user_id=1,
        message_id=1,
        text="",
        segments=[{"type": "image", "data": {"file": file, "url": "https://private"}}],
    )
    assert result.attachments == ()
    assert result.text == ""


def test_malformed_and_nested_segments_do_not_pollute_message(platform: Any) -> None:
    segments = [
        None,
        {"type": "image", "data": "wrong type"},
        {"type": "reply", "data": {"id": False}},
        {"type": "reply", "data": {"id": 0}},
        {"type": "reply", "data": {"id": 8}},
        {"type": "at", "data": {"qq": "../5"}},
        {"type": "at", "data": {"qq": 0}},
        {"type": "node", "data": {"content": [{"type": "at", "data": {"qq": 5}}]}},
        {
            "type": "file",
            "data": {
                "file_id": "opaque-id",
                "file": "https://ignored",
                "size": 10**5000,
                "name": "../secret.txt",
                "mime_type": "application/pdf\nsecret",
            },
        },
    ]
    result = platform.incoming_from_qq(
        user_id=1, message_id=1, text="", segments=iter(segments)
    )
    assert result.reply_to_message_id == "0"
    assert result.forwarded is False
    assert result.mention_user_ids == ()
    assert result.attachments == (
        platform.Attachment(platform.AttachmentKind.DOCUMENT, "opaque-id"),
    )
