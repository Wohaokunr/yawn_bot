"""成员 upsert、出站与帮助在适配器边界的集成测试。"""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_platform_command_access as command_tests
from nonebot.adapters.onebot.v11 import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_platform_command_access import _qq_event, _telegram_types

modules = command_tests.modules

PKG = "src.plugins.yawn_core"
SENDER_ID = 100
CHAT_ID = 101
QQ_GROUP_NAME = "QQ 群"
TELEGRAM_GROUP_NAME = "Telegram 群"


@pytest.fixture(scope="module")
def sources(modules: SimpleNamespace) -> SimpleNamespace:
    paths = {
        "presence": "presence",
        "profile": "platform.presence",
        "outbound": "platform.outbound",
        "message": "platform.message",
        "help": "help_panel",
        "catalog": "command_catalog",
        "users": "data_models.bot_user",
        "groups": "data_models.bot_group",
        "members": "data_models.user_group",
    }
    return SimpleNamespace(
        command=modules,
        **{
            key: importlib.import_module(f"{PKG}.{path}") for key, path in paths.items()
        },
    )


@pytest.mark.asyncio
async def test_platform_presence_keeps_equal_numbers_separate(
    sources: SimpleNamespace,
) -> None:
    user = sources.users.BotUser
    group = sources.groups.BotGroup
    member = sources.members.UserGroup
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    telegram_type, actor = _telegram_types(sources.command)
    telegram_event = telegram_type.model_construct()
    qq_bot = SimpleNamespace(
        call_api=AsyncMock(
            return_value={
                "group_name": QQ_GROUP_NAME,
            }
        )
    )
    telegram_bot = SimpleNamespace(call_api=AsyncMock())
    sources.profile.presence_profile.register(
        telegram_type,
        lambda _event: sources.profile.PresenceProfile(
            actor, nickname="TG 用户", group_name=TELEGRAM_GROUP_NAME
        ),
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda db: user.metadata.create_all(
                    db, tables=[user.__table__, group.__table__, member.__table__]
                )
            )
        factory = async_sessionmaker(engine)
        async with factory() as session:
            await sources.presence.track_user(qq_bot, _qq_event(role="admin"), session)
            qq_member = await session.get(member, (CHAT_ID, SENDER_ID))
            assert qq_member is not None
            assert qq_member.role == "admin"
            await sources.presence.track_user(telegram_bot, telegram_event, session)
            await sources.presence.track_user(qq_bot, _qq_event(role="member"), session)
            await sources.presence.track_user(qq_bot, _qq_event(group=False), session)
            qq_bot.call_api.assert_awaited_once_with("get_group_info", group_id=CHAT_ID)
            telegram_bot.call_api.assert_not_awaited()

            users = {
                row.platform: row for row in (await session.scalars(select(user))).all()
            }
            groups = {
                row.platform: row
                for row in (await session.scalars(select(group))).all()
            }
            assert {row.platform_id for row in users.values()} == {str(SENDER_ID)}
            assert {row.platform_id for row in groups.values()} == {str(CHAT_ID)}
            assert users["qq"].user_id == SENDER_ID
            assert groups["qq"].group_id == CHAT_ID
            assert groups["qq"].group_name == QQ_GROUP_NAME
            assert groups["telegram"].group_name == TELEGRAM_GROUP_NAME
            assert users["telegram"].user_id < 0
            assert groups["telegram"].group_id < 0
            assert users["telegram"].nickname == "TG 用户"
            memberships = (await session.scalars(select(member))).all()
            assert {(row.group_id, row.user_id, row.role) for row in memberships} == {
                (groups[platform].group_id, users[platform].user_id, "member")
                for platform in users
            }
            assert all(row.first_seen_at <= row.last_seen_at for row in memberships)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "api", "field"),
    [
        ("USER", "send_private_msg", "user_id"),
        ("GROUP", "send_group_msg", "group_id"),
    ],
)
async def test_qq_outbound_is_literal_and_binds_a_single_bot(
    sources: SimpleNamespace, kind: str, api: str, field: str
) -> None:
    ids = sources.command.identity
    qq = ids.ChatIdentity(
        ids.Platform.QQ, getattr(ids.IdentityKind, kind), str(CHAT_ID)
    )
    tg = ids.ChatIdentity(ids.Platform.TELEGRAM, qq.kind, qq.platform_id)
    bot = SimpleNamespace(call_api=AsyncMock(return_value={"message_id": -15}))
    outbound = sources.outbound.QQTextOutbound(bot)
    body = "[CQ:at,qq=100]"
    assert await outbound.send_text(sources.message.OutboundText(qq, body)) == "-15"
    (call,) = bot.call_api.await_args_list
    assert call.args == (api,)
    assert call.kwargs[field] == CHAT_ID
    assert call.kwargs["message"].type == "text"
    assert call.kwargs["message"].data == {"text": body}
    with pytest.raises(ValueError, match="只能映射 QQ"):
        await outbound.send_text(sources.message.OutboundText(tg, body))
    bot.call_api.assert_awaited_once()


@pytest.mark.asyncio
async def test_help_renders_text_for_telegram_and_for_qq_without_image(
    sources: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    help_page = sources.help
    tg_type, _ = _telegram_types(sources.command)
    tg_event = tg_type.model_construct()
    platform = sources.command.identity.Platform

    async def current_sections(event: object, _session: object) -> tuple:
        actor = sources.command.event.command_actor(event)
        context = sources.command.access.CommandAccessContext(
            user_id=SENDER_ID,
            group_id=CHAT_ID,
            platform=actor.sender.platform,
            enabled_features=frozenset({"checkin", "info", "werewolf", "rpg"}),
        )
        return help_page._collect_visible_sections(context=context)

    monkeypatch.setattr(help_page, "_current_help_sections", current_sections)
    render_menu = AsyncMock(return_value=None)
    render_detail = AsyncMock(return_value=None)
    send = AsyncMock()
    finish = AsyncMock()
    operation_finish = AsyncMock()
    monkeypatch.setattr(help_page, "render_help_menu", render_menu)
    monkeypatch.setattr(help_page, "render_command_sections", render_detail)
    monkeypatch.setattr(
        help_page, "help_cmd", SimpleNamespace(send=send, finish=finish)
    )
    monkeypatch.setattr(
        help_page,
        "operation_cmd",
        SimpleNamespace(finish=operation_finish),
    )

    events = (tg_event, _qq_event())
    for event in events:
        await help_page.handle_help_entry(event, None, None, Message())
        await help_page.handle_help_topic(event, None, None, Message("1"))
        await help_page.handle_operation(event, None)
    render_menu.assert_awaited_once()
    assert render_detail.await_count == len(events)
    for delivery in (send, finish, operation_finish):
        assert delivery.await_count == len(events)
        assert all(isinstance(call.args[0], str) for call in delivery.await_args_list)

    context = sources.command.access.CommandAccessContext(
        user_id=SENDER_ID,
        group_id=CHAT_ID,
        platform=platform.TELEGRAM,
        enabled_features=frozenset({"checkin", "info", "werewolf", "rpg"}),
    )
    visible = help_page._collect_visible_sections(context=context)
    assert {
        cmd.name for view in visible for _, group, _ in view.groups for cmd in group
    } == {
        "help",
        "操作",
        "签到",
        "签到状态",
        "面板",
        "好感",
        "好感榜",
        "好感周榜",
        "好感回忆",
        "羁绊徽章",
        "今日缘分",
        "叫我",
        "好感权益",
        "好感商店",
        "送礼",
        "兑换",
        "背包",
        "使用道具",
        "来信",
        "击掌",
        "好感任务",
        "周任务",
    }
    assert visible[0].section.entrypoint == "面板"


@pytest.mark.asyncio
async def test_qq_help_still_sends_image_when_available(
    sources: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    help_page = sources.help
    context = sources.command.access.CommandAccessContext(
        user_id=SENDER_ID,
        group_id=CHAT_ID,
    )
    monkeypatch.setattr(
        help_page,
        "_current_help_sections",
        AsyncMock(return_value=help_page._collect_visible_sections(context=context)),
    )
    monkeypatch.setattr(help_page, "render_help_menu", AsyncMock(return_value=b"png"))
    send = AsyncMock()
    monkeypatch.setattr(help_page, "help_cmd", SimpleNamespace(send=send))
    await help_page.handle_help_entry(_qq_event(), None, None, Message())
    send.assert_awaited_once()
    call = send.await_args
    assert call is not None
    assert call.args[0].type == "image"
