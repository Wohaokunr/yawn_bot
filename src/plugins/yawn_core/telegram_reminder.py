"""Telegram 群定时提醒。每次请求重新鉴权，只管理当前群。"""

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.model import User
from nonebot.plugin import on_message
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session
from sqlalchemy import select

from . import reminder
from .command_catalog import CommandSpec, PluginCommandGroup, register_command_group
from .command_identity import command_storage_ids
from .data_models.scheduled_reminder import ScheduledReminder
from .permission import can_manage_group, check_feature_permission
from .platform.identity import Platform
from .platform.message import IncomingMessage, OutboundText
from .platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    parse_telegram_command,
    reminder_reply_attachment,
    resolve_telegram_group_actor,
)
from .platform.telegram_rate_limit import TelegramOutboundAuthorizationError

_HELP = (
    "/定时提醒 创建 名称 | 每天 08:00 | 提醒内容\n"
    "时间也可写 一次 2099-01-02 08:00（北京时间）。\n"
    "可写 @用户名 或从群成员列表选人；正文以 @全体成员 加空格开头则尝试置顶。\n"
    "回复本群图片、语音或文件创建提醒，即可带上该附件。\n"
    "/定时提醒 列表 [页码]，或 查看/停用/启用/确认删除 编号。\n"
    "定时 Agent 任务：/定时提醒 Agent 列表。"
)
_MAX_ID_DIGITS = 18
_CREATE_FIELDS = 3
_PAGE_SIZE = 10
_MAX_PAGE = 30
_MAX_TEXT_UNITS = 4096
_PIN_PREFIX = "@全体成员"
_MAX_MEMBER_MENTIONS = 12
_NAMES = {"/定时提醒", "/提醒"}
register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_core.telegram_reminder",
        display_name="Telegram 群定时提醒",
        entrypoint="定时提醒",
        help_section="admin",
        commands=(
            CommandSpec(
                "定时提醒",
                "在当前群创建、列出、启停和删除提醒",
                aliases=("提醒",),
                scope="group",
                permission="group_admin",
                feature="reminder",
                platforms=frozenset({Platform.TELEGRAM}),
            ),
        ),
    )
)


def _request(bot: Bot, event: GroupMessageEvent) -> tuple[IncomingMessage, str] | None:
    incoming = incoming_from_telegram(event)
    if incoming is None or incoming.scope != "group":
        return None
    parsed = parse_telegram_command(incoming.text, bot.username)
    return (incoming, parsed[1]) if parsed and parsed[0] in _NAMES else None


def _matches(bot: Bot, event: GroupMessageEvent) -> bool:
    return _request(bot, event) is not None


_matcher = on_message(
    rule=Rule(_matches),
    priority=3,
    block=True,
    state={"_yawn_telegram_group_route": True},
)


async def _list(db: async_scoped_session, group_id: int, argument: str) -> str:
    page = (
        int(argument)
        if argument.isascii()
        and argument.isdigit()
        and len(argument) <= len(str(_MAX_PAGE))
        else 0
    )
    if not 1 <= page <= _MAX_PAGE:
        return f"页码为 1 至 {_MAX_PAGE}。"
    rows = (
        await db.scalars(
            select(ScheduledReminder)
            .where(ScheduledReminder.group_id == group_id)
            .order_by(ScheduledReminder.id)
            .offset((page - 1) * _PAGE_SIZE)
            .limit(_PAGE_SIZE + 1)
        )
    ).all()
    if not rows:
        return "本页没有本群提醒。"
    lines = [f"本群提醒（第 {page} 页）"]
    lines.extend(
        f"[{row.id}] {row.name}（{'启用' if row.enabled else '停用'}）"
        for row in rows[:_PAGE_SIZE]
    )
    if len(rows) > _PAGE_SIZE:
        lines.append(f"下一页：/定时提醒 列表 {page + 1}")
    return "\n".join(lines)


def _body_member_mentions(
    event: GroupMessageEvent, body: str
) -> list[tuple[int, int, int]]:
    # The parsed body is the final part of the original text, after both separators
    # and any pin prefix. Positions here are Python string indices, not Bot API units.
    original = event.original_message
    end = len(original.extract_plain_text().rstrip())
    start = end - len(body)
    offset = 0
    mentions = []
    for segment in original:
        next_offset = offset + len(str(segment))
        user = segment.data.get("user")
        if (
            segment.type == "text_mention"
            and isinstance(user, User)
            and user.id > 0
            and not user.is_bot
            and start <= offset < next_offset <= end
        ):
            mentions.append((offset - start, next_offset - start, user.id))
        offset = next_offset
    return mentions


async def _create(  # noqa: PLR0913
    db: async_scoped_session,
    group_id: int,
    user_id: int,
    bot_id: str,
    tail: str,
    *,
    event: GroupMessageEvent,
) -> str:
    fields = [part.strip() for part in tail.split("|", 2)]
    if len(fields) != _CREATE_FIELDS or not all(fields):
        return _HELP
    name, when, body = fields
    first, *rest = body.split(maxsplit=1)
    pin = first == _PIN_PREFIX
    if pin and not rest:
        return "请在 @全体成员 后填写提醒内容。"
    if pin:
        body = rest[0]
    if (
        len(name) > reminder._MAX_NAME_LENGTH
        or len(body.encode("utf-16-le")) // 2 > _MAX_TEXT_UNITS
    ):
        return "名称最多 64 个字符；正文最多 4096 个 UTF-16 单元。"
    mentions = _body_member_mentions(event, body)
    if len(mentions) > _MAX_MEMBER_MENTIONS:
        return f"每条提醒最多点名 {_MAX_MEMBER_MENTIONS} 位群成员。"
    row = await reminder._create_reminder(
        db,
        group_id=group_id,
        creator_user_id=user_id,
        name=name,
        schedule=reminder._parse_schedule(when),
        target_type="group",
        target_user_id=None,
        message=Message(MessageSegment.text(body)),
        telegram_bot_id=bot_id,
        telegram_pin=pin,
        telegram_mentions=mentions,
        telegram_attachment=reminder_reply_attachment(event),
    )
    return f"已创建本群提醒 [{row.id}] {row.name}。"


def _describe(row: ScheduledReminder) -> str:
    # 公开回复只显示本群的正文字段，不序列化内部 Bot 路由。
    parts = row.message_segments
    content = ""
    if len(parts) == 1 and parts[0].get("type") == "text":
        data = parts[0].get("data")
        if isinstance(data, dict) and isinstance(data.get("text"), str):
            content = data["text"]
            if parts[0].get("telegram_pin") is True:
                content = f"{_PIN_PREFIX} {content}"
            if isinstance(parts[0].get("telegram_attachment"), dict):
                content += "\n[含附件]"
    prefix = f"[{row.id}] {row.name}（{'启用' if row.enabled else '停用'}）\n"
    prefix += reminder._schedule_from_reminder(row).display + "\n"
    result = prefix + content
    if len(result.encode("utf-16-le")) // 2 > _MAX_TEXT_UNITS:
        # 留出标题、时间和省略号；不拆开 UTF-16 的代理对。
        return (
            result.encode("utf-16-le")[: (_MAX_TEXT_UNITS - 1) * 2].decode(
                "utf-16-le", errors="ignore"
            )
            + "…"
        )
    return result


async def _manage(  # noqa: PLR0911, PLR0913 - explicit command outcomes
    db: async_scoped_session,
    group_id: int,
    user_id: int,
    bot_id: str,
    argument: str,
    *,
    event: GroupMessageEvent,
) -> str:
    words = argument.split(maxsplit=1)
    action = words[0] if words else ""
    tail = words[1].strip() if words[1:] else ""
    if action == "列表":
        return await _list(db, group_id, tail or "1")
    if action == "创建":
        return await _create(db, group_id, user_id, bot_id, tail, event=event)
    if action not in {"查看", "停用", "启用", "确认删除"}:
        return _HELP
    if not tail.isascii() or not tail.isdigit() or len(tail) > _MAX_ID_DIGITS:
        return "请输入本群提醒编号。"
    row = await reminder._get_group_reminder(db, group_id, int(tail))
    if row is None:
        return "本群没有该提醒。"
    if action == "查看":
        return _describe(row)
    if action == "确认删除":
        rid = row.id
        await db.delete(row)
        await db.commit()
        reminder._remove_reminder_job(rid)
    else:
        await reminder._set_enabled(db, row, enabled=action == "启用")
    return f"已{'删除' if action == '确认删除' else action}本群提醒 [{tail}]。"


@_matcher.handle()
async def _handle(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session
) -> None:
    request = _request(bot, event)
    if request is None:
        return
    incoming, argument = request
    actor = await resolve_telegram_group_actor(bot, event)
    if actor is None or not can_manage_group(actor):
        reply = "只有已验证的本群管理员可以管理提醒。"
    else:
        user_id, group_id = await command_storage_ids(actor, session)
        if group_id is None or not await check_feature_permission(
            user_id, group_id, "reminder", session
        ):
            reply = "当前会话未开启定时提醒。"
        else:
            try:
                if argument.strip() == "确认":
                    from .yawn_agent.telegram_group_schedule_tools import (
                        confirm_group_schedule,
                    )

                    reply = await confirm_group_schedule(
                        bot, event, session, (user_id, group_id)
                    )
                elif argument.strip().startswith("Agent "):
                    from .yawn_agent.telegram_group_schedule_tools import (
                        native_group_agent_schedule,
                    )

                    reply = await native_group_agent_schedule(
                        bot, event, session, argument.strip().removeprefix("Agent "),
                    )
                else:
                    reply = await _manage(
                        session, group_id, user_id, bot.self_id, argument, event=event
                    )
            except TelegramOutboundAuthorizationError:
                return
            except ValueError as exc:
                reply = str(exc)
    if reply:
        await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, reply))
