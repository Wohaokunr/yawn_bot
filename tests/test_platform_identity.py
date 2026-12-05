"""平台无关身份与消息接口。"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

import nonebot
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAME_NUMBER = "100"


@pytest.fixture(scope="module")
def platform() -> Any:
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    if nonebot.get_plugin("yawn_core") is None:
        nonebot.load_from_toml("pyproject.toml")
    return importlib.import_module("src.plugins.yawn_core.platform")


def test_same_number_is_a_different_identity_per_platform_and_kind(
    platform: Any,
) -> None:
    qq_user = platform.qq_user(100)
    qq_group = platform.qq_group(100)
    telegram_user = platform.ChatIdentity(
        platform.Platform.TELEGRAM,
        platform.IdentityKind.USER,
        SAME_NUMBER,
    )
    telegram_group = platform.ChatIdentity(
        platform.Platform.TELEGRAM,
        platform.IdentityKind.GROUP,
        SAME_NUMBER,
    )

    assert qq_user == platform.ChatIdentity(
        platform.Platform.QQ,
        platform.IdentityKind.USER,
        SAME_NUMBER,
    )
    assert qq_user.platform_id == qq_group.platform_id == SAME_NUMBER
    identities = {
        qq_user: "qq-user",
        qq_group: "qq-group",
        telegram_user: "telegram-user",
        telegram_group: "telegram-group",
    }

    assert list(identities) == [qq_user, qq_group, telegram_user, telegram_group]
    assert identities[platform.qq_user(100)] == "qq-user"


@pytest.mark.parametrize("raw", ["", " ", " 100", "100 ", "10 0", "\n100"])
def test_platform_id_rejects_blank_or_padded_text(platform: Any, raw: str) -> None:
    with pytest.raises(ValueError):
        platform.ChatIdentity(
            platform.Platform.QQ,
            platform.IdentityKind.USER,
            raw,
        )


def test_identity_rejects_untyped_platform_and_kind(platform: Any) -> None:
    with pytest.raises(TypeError):
        platform.ChatIdentity("qq", platform.IdentityKind.USER, SAME_NUMBER)
    with pytest.raises(TypeError):
        platform.ChatIdentity(platform.Platform.QQ, "user", SAME_NUMBER)
    with pytest.raises(TypeError):
        platform.ChatIdentity(platform.Platform.QQ, platform.IdentityKind.USER, 100)


@pytest.mark.parametrize("value", [0, -1])
def test_qq_constructors_reject_non_positive_ids(platform: Any, value: int) -> None:
    with pytest.raises(ValueError):
        platform.qq_user(value)
    with pytest.raises(ValueError):
        platform.qq_group(value)


@pytest.mark.parametrize("value", ["100", True, False, 1.5])
def test_qq_constructors_reject_non_integers(platform: Any, value: object) -> None:
    with pytest.raises(TypeError):
        platform.qq_user(value)
    with pytest.raises(TypeError):
        platform.qq_group(value)


def test_private_qq_message_uses_the_sender_as_the_chat(platform: Any) -> None:
    message = platform.incoming_from_qq(user_id=100, message_id=7, text="早")

    assert message.platform is platform.Platform.QQ
    assert message.scope == "private"
    assert message.sender == message.chat == platform.qq_user(100)
    assert message.message_id == "7"
    assert message.text == "早"


def test_group_qq_message_keeps_the_sender_and_the_group_apart(platform: Any) -> None:
    message = platform.incoming_from_qq(
        user_id=100,
        message_id=8,
        text="在群里",
        group_id=100,
    )

    assert message.scope == "group"
    assert message.sender == platform.qq_user(100)
    assert message.chat == platform.qq_group(100)
    assert message.sender != message.chat
    assert message.sender.platform_id == message.chat.platform_id == SAME_NUMBER


def test_qq_incoming_keeps_a_negative_message_id(platform: Any) -> None:
    message = platform.incoming_from_qq(user_id=100, message_id=-5, text="早")

    assert message.message_id == "-5"


@pytest.mark.parametrize("message_id", [True, "7"])
def test_qq_incoming_rejects_non_integer_message_id(
    platform: Any, message_id: object
) -> None:
    with pytest.raises(TypeError):
        platform.incoming_from_qq(user_id=100, message_id=message_id, text="早")


@pytest.mark.parametrize("text", ["", "  两边留空  ", "第一行\n第二行"])
def test_qq_incoming_text_is_preserved_verbatim(platform: Any, text: str) -> None:
    message = platform.incoming_from_qq(user_id=100, message_id=1, text=text)

    assert message.text == text


def test_incoming_message_rejects_cross_platform_and_non_user_sender(
    platform: Any,
) -> None:
    qq_user = platform.qq_user(100)
    telegram_user = platform.ChatIdentity(
        platform.Platform.TELEGRAM,
        platform.IdentityKind.USER,
        SAME_NUMBER,
    )
    qq_group = platform.qq_group(200)

    with pytest.raises(ValueError):
        platform.IncomingMessage(
            sender=qq_user,
            chat=telegram_user,
            message_id="1",
            text="跨平台",
        )
    with pytest.raises(ValueError):
        platform.IncomingMessage(
            sender=qq_group,
            chat=qq_group,
            message_id="1",
            text="群不能当发送者",
        )


def test_private_chat_must_be_the_sender(platform: Any) -> None:
    with pytest.raises(ValueError):
        platform.IncomingMessage(
            sender=platform.qq_user(100),
            chat=platform.qq_user(101),
            message_id="1",
            text="不是同一个人",
        )


@pytest.mark.parametrize("text", ["", " ", "\t"])
def test_outbound_text_rejects_blank_text(platform: Any, text: str) -> None:
    with pytest.raises(ValueError):
        platform.OutboundText(platform.qq_user(100), text)


def test_telegram_group_message_uses_the_same_shape_and_is_not_a_qq_send(
    platform: Any,
) -> None:
    sender = platform.ChatIdentity(
        platform.Platform.TELEGRAM,
        platform.IdentityKind.USER,
        "42",
    )
    chat = platform.ChatIdentity(
        platform.Platform.TELEGRAM,
        platform.IdentityKind.GROUP,
        "-10042",
    )
    message = platform.IncomingMessage(
        sender=sender,
        chat=chat,
        message_id="9",
        text="到了",
    )

    assert message.platform is platform.Platform.TELEGRAM
    assert message.scope == "group"
    assert message.chat.platform_id == "-10042"
    with pytest.raises(ValueError):
        platform.qq_outbound_call(platform.OutboundText(chat, "到了"))


def test_qq_outbound_maps_user_and_group_onto_onebot_calls(platform: Any) -> None:
    user = platform.qq_user(100)
    group_identity = platform.qq_group(200)
    private = platform.qq_outbound_call(platform.OutboundText(user, "私聊"))
    group = platform.qq_outbound_call(platform.OutboundText(group_identity, "群里"))

    assert private.api == "send_private_msg"
    assert private.id_field == "user_id"
    assert private.target_id == int(user.platform_id)
    assert private.text == "私聊"
    assert group.api == "send_group_msg"
    assert group.id_field == "group_id"
    assert group.target_id == int(group_identity.platform_id)
    assert group.text == "群里"


def test_qq_outbound_rejects_non_canonical_qq_ids(platform: Any) -> None:
    padded = platform.ChatIdentity(
        platform.Platform.QQ,
        platform.IdentityKind.USER,
        "0100",
    )
    negative = platform.ChatIdentity(
        platform.Platform.QQ,
        platform.IdentityKind.GROUP,
        "-5",
    )

    with pytest.raises(ValueError):
        platform.qq_outbound_call(platform.OutboundText(padded, "不去"))
    with pytest.raises(ValueError):
        platform.qq_outbound_call(platform.OutboundText(negative, "不去"))


def test_message_metadata_defaults_are_backward_compatible(platform: Any) -> None:
    message = platform.incoming_from_qq(user_id=100, message_id=1, text="text")
    assert message.attachments == ()
    assert message.reply_to_message_id is None
    assert message.forwarded is False
    assert message.mention_user_ids == ()


def test_attachment_and_message_metadata_use_immutable_values(platform: Any) -> None:
    attachment = platform.Attachment(
        platform.AttachmentKind.DOCUMENT,
        "opaque_document_id",
        size_bytes=0,
        mime_type="application/pdf",
        file_name="样例.pdf",
    )
    sender = platform.qq_user(100)
    message = platform.IncomingMessage(
        sender,
        sender,
        "42",
        "",
        attachments=(attachment,),
        reply_to_message_id="41",
        forwarded=True,
        mention_user_ids=("99",),
    )
    assert message.attachments[0].file_name == "样例.pdf"
    assert message.reply_to_message_id == "41"
    assert message.forwarded
    assert message.mention_user_ids == ("99",)
    with pytest.raises(ValueError, match="非负字节数"):
        platform.Attachment(platform.AttachmentKind.PHOTO, "opaque_id", size_bytes=-1)
    with pytest.raises(ValueError, match="附件 ID"):
        platform.Attachment(platform.AttachmentKind.PHOTO, "foo bar")
    with pytest.raises(TypeError, match="附件"):
        platform.IncomingMessage(sender, sender, "42", "", attachments=[attachment])
    with pytest.raises(ValueError, match="消息 ID"):
        platform.IncomingMessage(sender, sender, "42", "", reply_to_message_id=" ")
