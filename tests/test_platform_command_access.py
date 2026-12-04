"""命令作用域走 NoneBot 规则，平台身份与功能数据分别匹配。"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import nonebot
import pytest
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
from nonebot.exception import SkippedException

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ACTOR_ID = 100
GROUP_ID = 101


@pytest.fixture(scope="module")
def modules() -> SimpleNamespace:
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    if nonebot.get_plugin("yawn_core") is None:
        nonebot.load_from_toml("pyproject.toml")
    paths = {
        "actor": "platform.command",
        "identity": "platform.identity",
        "event": "platform.event_access",
        "definition": "command_definition",
        "storage": "command_identity",
        "access": "command_access",
        "permission": "permission",
        "su": "superuser",
    }
    return SimpleNamespace(
        **{
            key: importlib.import_module(f"src.plugins.yawn_core.{path}")
            for key, path in paths.items()
        }
    )


def _qq_event(
    *, group: bool = True, role: str = "member"
) -> GroupMessageEvent | PrivateMessageEvent:
    data = {
        "time": 0,
        "self_id": 200,
        "post_type": "message",
        "sub_type": "normal" if group else "friend",
        "user_id": ACTOR_ID,
        "message_type": "group" if group else "private",
        "message_id": 1,
        "message": "/帮助",
        "raw_message": "/帮助",
        "font": 0,
        "sender": {"role": role},
    }
    if group:
        return GroupMessageEvent.model_validate({**data, "group_id": GROUP_ID})
    return PrivateMessageEvent.model_validate(data)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scope", "group_allowed", "private_allowed"),
    [
        ("all", True, True),
        ("group", True, False),
        ("private", False, True),
    ],
)
async def test_qq_matcher_scope(
    modules: SimpleNamespace, scope: str, *, group_allowed: bool, private_allowed: bool
) -> None:
    definition = modules.definition.CommandDefinition(
        name="帮助", description="帮助", scope=scope
    )
    rule = modules.definition._scope_rule(definition)
    assert await rule(None, _qq_event(), {}) is group_allowed
    assert await rule(None, _qq_event(group=False), {}) is private_allowed


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        ("owner", True),
        ("admin", True),
        ("member", False),
        ("unknown", False),
    ],
)
def test_qq_admin_and_unknown_events(
    modules: SimpleNamespace, role: str, *, allowed: bool
) -> None:
    assert modules.permission.is_group_admin(_qq_event(role=role)) is allowed
    assert not modules.permission.is_group_admin(_qq_event(group=False, role="admin"))
    other = SimpleNamespace(user_id=ACTOR_ID, sender=SimpleNamespace(role="owner"))
    assert modules.event.command_actor(other) is None
    assert not modules.permission.can_manage_group(other)


def _telegram_types(modules: SimpleNamespace) -> tuple[type[Event], Any]:
    identity = modules.identity

    class TestTelegramEvent(Event):
        def get_type(self) -> str:
            return "message"

        def get_event_name(self) -> str:
            return "telegram-test"

        get_event_description = get_event_name

        def get_user_id(self) -> str:
            return str(ACTOR_ID)

        def get_session_id(self) -> str:
            return str(GROUP_ID)

        def is_tome(self) -> bool:
            return False

        def get_message(self) -> Any:
            raise NotImplementedError

    sender = identity.ChatIdentity(
        identity.Platform.TELEGRAM, identity.IdentityKind.USER, str(ACTOR_ID)
    )
    chat = identity.ChatIdentity(
        identity.Platform.TELEGRAM, identity.IdentityKind.GROUP, str(GROUP_ID)
    )
    actor = modules.actor.CommandActor(sender, chat)
    modules.event.command_actor.register(TestTelegramEvent, lambda _event: actor)
    return TestTelegramEvent, actor


@pytest.mark.asyncio
async def test_platform_permissions_do_not_use_same_number_qq_roles_or_features(
    modules: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    event_type, actor = _telegram_types(modules)
    event = event_type.model_construct()
    config = frozenset({str(ACTOR_ID)})
    monkeypatch.setattr(modules.su, "superuser_ids", lambda: config)
    monkeypatch.setattr(modules.su, "full_access_enabled", lambda: True)
    assert modules.permission.can_manage_group(_qq_event())
    assert not modules.permission.can_manage_group(event)
    assert not modules.permission.can_manage_group(_qq_event(group=False))

    assert await modules.definition._scope_rule(
        modules.definition.CommandDefinition(
            name="帮助",
            description="帮助",
            scope="group",
            platforms=frozenset({modules.identity.Platform.TELEGRAM}),
        )
    )(None, event, {})
    game_access = Mock(side_effect=AssertionError("Telegram 不能进入 QQ 游戏"))
    monkeypatch.setattr(modules.access, "resolve_game_access", game_access)

    # 先拒绝未登记的 Telegram 身份；不会继续读 QQ 的裸数字权限。
    features = AsyncMock(return_value=[("info", "个人信息", False, "用户覆盖")])
    monkeypatch.setattr(modules.access, "get_user_feature_status", features)
    session = SimpleNamespace(scalar=AsyncMock(return_value=None))
    with pytest.raises(SkippedException):
        await modules.access.resolve_command_access_context(event, session)
    session.scalar = AsyncMock(side_effect=[-1, None])
    with pytest.raises(SkippedException):
        await modules.access.resolve_command_access_context(event, session)
    features.assert_not_awaited()

    # 模拟持久层已存在的 Telegram 用户/群映射。
    internal_user, internal_group = -1, -2
    session.scalar = AsyncMock(side_effect=[internal_user, internal_group])
    context = await modules.access.resolve_command_access_context(event, session)
    assert (context.user_id, context.group_id) == (internal_user, internal_group)
    assert not context.is_superuser
    assert not context.is_group_admin
    assert not context.feature_enabled("info")
    features.assert_awaited_once_with(internal_user, internal_group, session)
    user_query, group_query = [
        str(item.args[0].compile(compile_kwargs={"literal_binds": True}))
        for item in session.scalar.await_args_list
    ]
    assert "platform = 'telegram'" in user_query and f"'{ACTOR_ID}'" in user_query
    assert "platform = 'telegram'" in group_query and f"'{GROUP_ID}'" in group_query
    game_access.assert_not_called()

    config = frozenset({f"telegram:{actor.sender.platform_id}"})
    assert not modules.permission.can_manage_group(_qq_event())
    assert modules.permission.can_manage_group(event)
    monkeypatch.setattr(modules.su, "full_access_enabled", lambda: False)
    assert not modules.permission.can_manage_group(event)


def test_feature_denial_remains_qq_text_segment(modules: SimpleNamespace) -> None:
    actor = modules.event.command_actor(_qq_event())
    text = "[CQ:at,qq=100]"
    reply = modules.event.command_reply_text(actor, text)
    assert reply.type == "text"
    assert reply.data == {"text": text}
