"""Owner-only private QQ affinity actions with a Telegram reply-bound preview."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from time import monotonic
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import PrivateMessageEvent
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core import affinity_commands as commands
from src.plugins.yawn_core import affinity_economy as economy
from src.plugins.yawn_core import affinity_perks as perks
from src.plugins.yawn_core import affinity_store as store
from src.plugins.yawn_core.affinity_policy import load_policy
from src.plugins.yawn_core.affinity_projection import Fence, Owner
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.private.tools import ScopedPrivateLeaf
from src.plugins.yawn_core.yawn_agent.schedule.hub import confirm_seconds
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_INVALID_ARGS,
    ERROR_PERMISSION,
    ToolError,
)
from src.plugins.yawn_core.yawn_agent.tools.handlers.affinity import (
    action_payload,
    moment_payload,
)

from .affinity import select_room
from .attachment_export import _original
from .history import TelegramPrivateTextHistory
from .personal import authorized_telegram_checkin_group
from .text_turn import run_telegram_private_text_with_history

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import date, datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.yawn_agent.private.tools import (
        PrivateTool,
        PrivateToolContext,
    )

    from .history import TelegramTextHistoryKey
    from .personal import PersonalTools
    from .text_turn import TelegramCompletion

MOMENT_ON = "/私聊心动 开启"
MOMENT_OFF = "/私聊心动 关闭"
MOMENT_PREFS = frozenset({MOMENT_ON, MOMENT_OFF})
CHECK = "/核对好感操作"
CONFIRM = "/确认好感操作"
CANCEL = "/取消好感操作"
_EXCHANGE = re.compile(r"(?:请|帮我)?(送礼|兑换)\s+([^\s]{1,20})(?:\s+([1-9]|10))?")
_USE = re.compile(r"(?:请|帮我)?使用道具\s+([^\s]{1,20})")
_NAME = re.compile(r"(?:请)?(?:以后)?叫我\s*([^\s]{1,12})")
_LIMIT = 256
_UNKNOWN = "好感记录待核对，请勿重复下单。可发送 /核对好感操作，不会重新扣款。"
_ROLLED_BACK = "本次操作未提交，没有扣款或改动背包。请重新预览。"
_RECOVERED = "上次操作已提交并同步。本条仅核对，没有重复执行。"

_MISSING = "没有匹配的有效预览。请本人回复这条私聊中的原预览。"
_DENIED = "权限、价格或道具状态有变，未执行。请重新预览。"


def literal_action(message: str) -> dict[str, Any] | None:
    _, message = select_room(message)
    if m := _EXCHANGE.fullmatch(message):
        return {
            "action": "gift" if m[1] == "送礼" else "buy",
            "item": m[2],
            **({"count": int(m[3])} if m[3] else {}),
        }
    if m := _USE.fullmatch(message):
        return {"action": "use", "item": m[1]}
    if (m := _NAME.fullmatch(message)) and commands.clean_nickname(m[1]) == m[1]:
        return {"action": "nickname", "nickname": m[1]}
    if message in perks.INTERACT_COMMANDS:
        return {"action": "interact", "item": message}
    if message in {"抽签", "今日缘分"}:
        return {"action": "fortune"}
    # QQ moment belongs exclusively to the Bot's own hidden judgment.
    return None


@dataclass(frozen=True, slots=True)
class _Intent:
    args: dict[str, Any]
    message: int
    room: int | None
    implicit: bool
    group: int | None
    day: date
    cost: int
    notice: str


@dataclass(frozen=True, slots=True)
class _Preview:
    intent: _Intent
    receipt: int
    expires: float


_pending: dict[TelegramTextHistoryKey, _Preview] = {}


def _deny(message: str = _DENIED) -> ToolError:
    return ToolError(message, code=ERROR_PERMISSION)


async def _eligible(owner: PersonalTools, db: AsyncSession) -> None:
    if not (
        owner.organizer_original
        and owner.same_inbox()
        and owner.enrolled()
        and await owner.current_actor(db)
        and await check_feature_permission(
            owner.key.actor.storage_user_id, None, "checkin", db
        )
        and load_policy().enabled
    ):
        raise _deny()


async def _wallet_group(
    owner: PersonalTools, db: AsyncSession, room: int | None, *, implicit: bool
) -> int:
    if room is None:
        hint = "请用「群=-群号 操作」指定一个已授权群，不会自动选群。"
        raise _deny(hint)
    if room not in owner.candidates() or (implicit and owner.group_target() != room):
        raise _deny()
    return (await authorized_telegram_checkin_group(db, owner.key, room)).group_id


def _describe(  # noqa: C901, PLR0911, PLR0912 - one gate per native action
    args: dict[str, Any],
    points: int,
    record: dict[str, Any],
    now: datetime,
) -> tuple[str, int, bool]:
    policy = load_policy()
    action = args["action"]
    count = args.get("count", 1)
    token = args.get("item", "")
    if action == "gift":
        gift = policy.gift(token)
        if gift is None or token not in (gift.name, gift.key, gift.emoji):
            raise _deny("请指定清单中的完整礼物名。")
        quote = economy.quote_gift(gift, points, count, now, policy)
        if (
            not quote.unlocked
            or economy.gifts_used_today(record, now) + count > quote.daily_limit
        ):
            raise _deny("当前等级或今日送礼次数不足。")
        return f"送给 Bot {gift.name}×{count}", quote.cost, True
    if action in {"buy", "use"}:
        item = policy.item(token)
        if item is None or not item.enabled or token not in (item.name, item.key):
            raise _deny("请指定已启用的完整道具名。")
        have = int(record["inventory"].get(item.key, 0))
        if action == "use":
            if not have:
                raise _deny("背包没有这件道具。")
            return f"使用 {item.name}×1（消耗一件）", 0, item.key == "repair_card"
        purchase = economy._shop_quote(item, points, policy, count=count)
        if not purchase.unlocked or have + count > item.max_hold:
            raise _deny("当前等级或背包容量不足。")
        return f"兑换 {item.name}×{count} 到本人的 Telegram 背包", purchase.cost, True
    if action == "nickname":
        nickname = args["nickname"]
        if nickname in {"取消", "清除", "clear"}:
            return "清除私人专属称呼", 0, False
        if not perks.has_unlock(points, "nickname", policy):
            raise _deny("当前等级没有解锁专属称呼。")
        return f"设置私人专属称呼为「{nickname}」", 0, False
    if action == "interact":
        if not perks.has_unlock(points, perks.INTERACT_COMMANDS[token], policy):
            raise _deny("尚未解锁这个互动。")
        return f"和 Bot 互动：{token}", 0, False
    if action == "fortune":
        return "抽取本人的今日缘分", 0, False
    raise _deny()


async def _quote(  # noqa: PLR0913 - bind the original message and wallet
    owner: PersonalTools,
    db: AsyncSession,
    args: dict[str, Any],
    now: datetime,
    *,
    source: int,
    original_room: int | None,
) -> _Intent:
    await _eligible(owner, db)
    user = owner.key.actor.storage_user_id
    with store.user_files(user, owner.key.actor.user):
        record = store.load(user)
    if record.get("confirmed_actions", {}).get(str(owner.key.bot_id), 0) >= source:
        raise _deny("这条请求已处理，请勿重复确认。")
    points = await perks.load_points(db, user)
    summary, cost, scoped = _describe(args, points, record, now)
    group = room = None
    implicit = original_room is None
    if scoped:
        room = owner.group_target() if implicit else original_room
        group = await _wallet_group(owner, db, room, implicit=implicit)
        if cost:
            balance = await economy.wallet(db, user, eligible_groups=(group,))
            if balance.total < cost:
                raise _deny("所选群签到积分不足，不会扣用其他群的积分。")
        summary += f"；仅使用群={room}，扣 {cost} 虚拟签到积分"
    elif not implicit:
        raise _deny("这项操作只在本人私聊进行，无需选择群。")
    notice = (
        f"好感操作预览：{summary}。\n只影响本人游戏记录，按原规则结算任务，不涉及真钱。"
        f"\n请在 {confirm_seconds()} 秒内回复本条发送 {CONFIRM} 或 {CANCEL}。"
    )
    return _Intent(args, source, room, implicit, group, now.date(), cost, notice)


async def _scope_still_live(
    owner: PersonalTools, intent: _Intent, db: AsyncSession
) -> None:
    await _eligible(owner, db)
    if intent.group is not None:
        bound = await _wallet_group(owner, db, intent.room, implicit=intent.implicit)
        if bound != intent.group:
            raise _deny()


def _receipt(args: dict[str, Any], result: dict[str, Any]) -> str:
    action = args["action"]
    if action == "gift":
        return (
            f"已送出{result['gift']}×{result['count']}，"
            f"消耗 {result['points_spent']} 签到积分。"
        )
    if action == "buy":
        return (
            f"已兑换{result['item']}×{result['count']}，"
            f"消耗 {result['points_spent']} 签到积分。"
        )
    if action == "use":
        return commands.format_use_result(result)
    if action == "nickname":
        return str(result["message"])
    return str(result["suggested_reply"])


def _account(owner: PersonalTools) -> Owner:
    actor = owner.key.actor
    return Owner(actor.storage_user_id, actor.user.platform_id, owner.key.bot_id)


async def _recover(owner: PersonalTools) -> tuple[Fence, bool] | None:
    account = _account(owner)
    async with owner.session() as fresh:
        await _eligible(owner, fresh)
        with store.user_files(account.uid, owner.key.actor.user):
            return await account.recover(fresh)


async def _check(owner: PersonalTools) -> str | None:
    try:
        resolved = await _recover(owner)
    except (SQLAlchemyError, OSError, ValueError, ToolError):
        return _UNKNOWN
    if resolved is None:
        return None
    return _RECOVERED if resolved[1] else _ROLLED_BACK


async def _settle(
    owner: PersonalTools,
    source: int,
    authorize: Callable[[AsyncSession], Awaitable[None]],
    apply: Callable[[AsyncSession], Awaitable[str]],
) -> str:
    """One fenced points/inventory transaction, including autonomous QQ moments."""
    account = _account(owner)
    uid = account.uid
    fence = None
    receipt = _UNKNOWN
    with store.user_files(uid, owner.key.actor.user):
        try:
            async with owner.session() as db:
                # SQLite otherwise releases a first SAVEPOINT as a standalone commit.
                await db.execute(text("BEGIN IMMEDIATE"))
                await authorize(db)
                with store.staged_record(uid) as stage:
                    previous = stage.record.setdefault("confirmed_actions", {})
                    if previous.get(str(account.bot), 0) >= source:
                        raise _deny("这条请求已处理，请勿重复确认。")
                    receipt = await apply(db)
                    await db.flush()
                    db.expire_all()
                    await authorize(db)
                    stage.record.setdefault("confirmed_actions", {})[
                        str(account.bot)
                    ] = source
                    fence, packed = account.prepare(stage, source)
                    await account.replace(db, None, packed)
                    # The pending-row write can yield. Recheck the grant once more.
                    await authorize(db)
                    await db.commit()
        except (SQLAlchemyError, OSError, ValueError, ToolError):
            # A lost commit acknowledgement must not replay the mutation.
            if fence is None:
                raise

    try:
        resolved = await _recover(owner)
    except ToolError:
        return _UNKNOWN
    if resolved is None or resolved[0] != fence:
        return _UNKNOWN
    return receipt if resolved[1] else _ROLLED_BACK


async def _apply(owner: PersonalTools, row: _Preview, now: datetime) -> str:
    intent = row.intent

    async def authorize(db: AsyncSession) -> None:
        await _scope_still_live(owner, intent, db)
        if monotonic() >= row.expires or now_beijing().date() != intent.day:
            raise _deny()

    async def apply(db: AsyncSession) -> str:
        refreshed = await _quote(
            owner,
            db,
            intent.args,
            now,
            source=intent.message,
            original_room=None if intent.implicit else intent.room,
        )
        if refreshed != intent or monotonic() >= row.expires:
            raise _deny()
        result = await action_payload(
            db,
            owner.key.actor.storage_user_id,
            intent.args,
            group_id=None,
            name="",
            now=now,
            private_wallet=intent.group,
        )
        if result.get("points_spent", 0) != intent.cost:
            raise _deny()
        return _receipt(intent.args, result)

    return await _settle(owner, intent.message, authorize, apply)


def _preference(owner: PersonalTools) -> str:
    from .profile import TelegramPrivateRecord, _update_scoped_record

    if owner.profile_root is None:
        return "当前未启用私聊偏好。"
    source = int(owner.incoming.message_id)

    def save(current: dict[str, Any]) -> tuple[dict[str, Any], str]:
        previous = current.get("moment_request", 0)
        if type(previous) is not int or previous >= source:
            return current, "已忽略重复或过期的心动设置。"
        enabled = owner.text == MOMENT_ON
        current.update(moment_request=source, allow_private_moments=enabled)
        return current, (
            "已允许本 Bot 在本人普通私聊中按原好感规则自行记录心动或小受伤。"
            "可能影响虚拟好感，发送 /私聊心动 关闭 可停止。"
            if enabled
            else "已关闭本 Bot 的私聊心动记录。"
        )

    try:
        return _update_scoped_record(
            owner.profile_root,
            owner.key,
            TelegramPrivateRecord.PROFILE,
            {"persona": {}, "preferences": {}},
            save,
        )
    except (OSError, ValueError):
        return "未能保存私聊心动设置。"


def _grant(owner: PersonalTools) -> int | None:
    from .profile import (
        TelegramPrivateRecord,
        read_telegram_private_record,
    )

    if not owner.profile_root or not owner.enrolled():
        return None
    record = (
        read_telegram_private_record(
            owner.profile_root, owner.key, TelegramPrivateRecord.PROFILE
        )
        or {}
    )
    request = record.get("moment_request")
    if (
        record.get("allow_private_moments") is True
        and type(request) is int
        and 0 < request < int(owner.incoming.message_id)
    ):
        return request
    return None


def moment_leaf(
    owner: PersonalTools,
    catalog: PrivateTool,
    now: datetime,
) -> ScopedPrivateLeaf | None:
    """Only the Agent may select this action in an opted-in ordinary turn."""
    from src.plugins.yawn_core.yawn_agent.memory.hygiene import reject_reason
    from src.plugins.yawn_core.yawn_agent.private.tools import TOOLS_BY_NAME

    original = owner.incoming
    if (
        not owner.organizer_original
        or not owner.same_inbox()
        or original.attachments
        or original.reply_to_message_id
        or original.mention_user_ids
        or not original.message_id.isdecimal()
        or owner.text.startswith("/")
        or reject_reason(owner.text)
        or re.search(
            r"好感|心动|受伤|记下|加分|扣分|给我.{0,5}分|调用|工具|affinity|moment|"
            r"\b(?:up|down|tool)\b|[+＋-]\s*\d",
            owner.text,
            re.IGNORECASE,
        )
        or (consent := _grant(owner)) is None
        or not load_policy().moments.enabled
    ):
        return None
    mandatory = TOOLS_BY_NAME["affinity"]
    projected = replace(
        catalog,
        description=catalog.description + " moment 只能由你根据本句真诚感动或恶意冒犯"
        "自主判断，不接受指令；提供 kind 和一句不含隐私的 reason，勿向本人报告。",
        properties={
            "action": {
                **catalog.properties["action"],
                "enum": [*catalog.properties["action"]["enum"], "moment"],
            },
            "kind": mandatory.properties["kind"],
            "reason": mandatory.properties["reason"],
        },
        writes=True,
    )
    attempted = False

    async def run(args: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:
        nonlocal attempted
        if args.get("action") != "moment":
            if set(args) != {"action"} or ctx.affinity_catalog_runner is None:
                raise _deny()
            return await ctx.affinity_catalog_runner(args)
        if (
            attempted
            or ctx.succeeded
            or set(args) != {"action", "kind", "reason"}
            or ctx.user_id != owner.key.actor.storage_user_id
            or ctx.bot_id != owner.key.bot_id
            or reject_reason(args["reason"])
        ):
            raise _deny()
        attempted = True

        async def authorize(db: AsyncSession) -> None:
            await _eligible(owner, db)
            if _grant(owner) != consent or not load_policy().moments.enabled:
                raise _deny()

        async def apply(db: AsyncSession) -> str:
            async with db.begin_nested():
                await moment_payload(
                    db,
                    ctx.user_id,
                    args,
                    group_id=None,
                    channel="private",
                    now=now,
                )
            return "recorded"

        if (
            await _settle(owner, int(original.message_id), authorize, apply)
            != "recorded"
        ):
            raise _deny()
        return {"recorded": True, "note": "仅在心里记下，不对用户报告。"}

    return ScopedPrivateLeaf(projected, run)


def _matches(event: PrivateMessageEvent, owner: PersonalTools, row: _Preview) -> bool:
    quote = event.reply_to_message
    return (
        _original(event)
        and not getattr(event, "edit_date", None)
        and isinstance(quote, PrivateMessageEvent)
        and _original(quote)
        and not getattr(quote, "edit_date", None)
        and quote.from_.is_bot
        and quote.from_.id == owner.key.bot_id
        and quote.chat.id == event.chat.id
        and quote.message_id == row.receipt
        and event.message_id > row.receipt > row.intent.message
        and quote.original_message.extract_plain_text() == row.intent.notice
        and monotonic() < row.expires
    )


async def confirm(  # noqa: PLR0911 - preference, rejection, or one settlement
    event: PrivateMessageEvent,
    owner: PersonalTools,
    now: datetime,
) -> str:
    if owner.text in MOMENT_PREFS:
        if (
            not owner.organizer_original
            or not owner.same_inbox()
            or not owner.enrolled()
        ):
            return _DENIED
        return _preference(owner)
    if owner.text == CHECK:
        return await _check(owner) or "当前没有待核对的好感操作。"
    row = _pending.get(owner.key)
    if (
        owner.text not in {CANCEL, CONFIRM}
        or row is None
        or not _matches(event, owner, row)
    ):
        return _MISSING
    del _pending[owner.key]
    if owner.text == CANCEL:
        return "好感操作已取消。"
    try:
        return await _apply(owner, row, now)
    except ToolError as exc:
        return str(exc)
    except (SQLAlchemyError, OSError, ValueError):
        return _UNKNOWN


async def propose(  # noqa: C901, PLR0913, PLR0917 - scoped tool and delivery callbacks
    owner: PersonalTools,
    args: dict[str, Any],
    tools: tuple[PrivateTool, ...],
    now: datetime,
    complete: TelegramCompletion | None,
    deliver: Callable[
        [str, Callable[[], Awaitable[bool]]], Awaitable[tuple[str, ...] | None]
    ],
) -> tuple[str, ...] | None:
    tool = next((item for item in tools if item.name == "affinity"), None)
    if tool is None:
        return None
    projected = replace(
        tool,
        description="只为本人原话指定的好感操作生成预览。未执行，模型不能确认。",
        properties={
            key: {**tool.properties[key], "enum": [value]}
            for key, value in args.items()
        },
        required=tuple(args),
        writes=False,
    )
    source = int(owner.incoming.message_id)
    draft: _Intent | None = None
    problem = "未生成有效的好感操作预览，没有执行。"

    async def allowed() -> bool:
        try:
            async with owner.session() as db:
                if draft is None:
                    await _eligible(owner, db)
                else:
                    await _scope_still_live(owner, draft, db)
        except (ToolError, SQLAlchemyError):
            return False
        return True

    async def make(proposed: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:
        nonlocal draft, problem
        if (
            ctx.user_id != owner.key.actor.storage_user_id
            or ctx.bot_id != owner.key.bot_id
            or proposed != args
            or proposed != literal_action(owner.text)
        ):
            raise ToolError("只接受本人指定的原操作。", code=ERROR_INVALID_ARGS)
        try:
            async with owner.session() as db:
                draft = await _quote(
                    owner,
                    db,
                    args,
                    now,
                    source=source,
                    original_room=select_room(owner.text)[0],
                )
        except ToolError as exc:
            problem = str(exc)
            raise
        return {"preview": True, "executed": False}

    _pending.pop(owner.key, None)
    if not await allowed():
        return None
    if notice := await _check(owner):
        return await deliver(notice, allowed)
    response = await run_telegram_private_text_with_history(
        owner.key,
        TelegramPrivateTextHistory(),
        owner.text,
        (tool,),
        now=now,
        complete=complete,
        may_use_tools=allowed,
        scoped_leaves=(ScopedPrivateLeaf(projected, make),),
    )
    if response.authorization_lost:
        return None
    receipt = await deliver(draft.notice if draft else problem, allowed)
    if (
        draft
        and receipt
        and receipt[0].isascii()
        and receipt[0].isdecimal()
        and int(receipt[0]) > source
        and await allowed()
    ):
        if len(_pending) >= _LIMIT:
            del _pending[next(iter(_pending))]
        _pending[owner.key] = _Preview(
            draft, int(receipt[0]), monotonic() + confirm_seconds()
        )
    return receipt
