"""Telegram 单 Bot 配置与 Bot API 长轮询兼容。"""

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Literal, cast

from nonebot import get_plugin_by_module_name, logger
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.adapters.telegram.event import (
    Event,
    GroupMessageEvent,
    PrivateMessageEvent,
)
from nonebot.adapters.telegram.exception import (
    ActionFailed,
    ApiNotAvailable,
    NetworkError,
)
from nonebot.adapters.telegram.model import (
    LinkPreviewOptions,
    MessageEntity,
    ReactionTypeEmoji,
    ReplyParameters,
    User,
)
from nonebot.drivers import (
    DEFAULT_TIMEOUT,
    ASGIMixin,
    Driver,
    HTTPClientMixin,
    Request,
    Response,
    Timeout,
)
from pydantic import BaseModel, ConfigDict, SecretStr, TypeAdapter, ValidationError

from src.yawn_binding import BINDING_CODE, BINDING_COMMANDS, binding_command

from .yawn_telegram_media_update import (
    has_native_media,
    parse_media_update,
    parse_private_attachment_export_update,
)
from .yawn_telegram_self_check import (
    AdminState,
    aggregate_group_roles,
    check_group_roles,
    parse_capture_targets,
    parse_self_check_groups,
    privacy_state,
)
from .yawn_telegram_webhook import webhook_origin

if TYPE_CHECKING:
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer


_PRIVATE_ATTACHMENT_DESCRIPTION = (
    "Telegram private attachment command (content omitted)"
)
_PRIVATE_GROUP_DOCUMENT = "Telegram private group document (content omitted)"
_PRIVATE_INBOX_DESCRIPTION = "Telegram private inbox command (content omitted)"
_PRIVATE_STICKER_DESCRIPTION = "Telegram private sticker collection (content omitted)"
_PRIVATE_RELAY_COMMANDS = frozenset(
    {
        "/转告到群",
        "/文件到群",
        "/代改群名",
        "/代发群公告",
        "/查看我的群公告",
        "/查看我的群代办记录",
        "/撤销我的群公告",
        "/代问到群",
        "/查看群代问回复",
        "/完成私聊代办",
        "/共享群记忆",
        "/我的互通记忆",
        "/撤销共享记忆",
        "/确认转告",
        "/取消转告",
    }
)
_PRIVATE_COMMAND_DESCRIPTIONS = {
    **dict.fromkeys(BINDING_COMMANDS, "Telegram memory binding (content omitted)"),
    **dict.fromkeys(
        ("/授权记忆原文", "/查我的记忆", "/预览忘记", "/确认忘记", "/取消忘记"),
        "Telegram private owner memory (content omitted)",
    ),
    "/记住": "Telegram private note command (content omitted)",
    "/私聊心动": "Telegram private preference (content omitted)",
    "/语音": "Telegram private voice command (content omitted)",
    "/发回附件": _PRIVATE_ATTACHMENT_DESCRIPTION,
    "/文件入箱": _PRIVATE_INBOX_DESCRIPTION,
    "/收藏表情": _PRIVATE_STICKER_DESCRIPTION,
    "/网页登录": "Telegram private WebUI command (content omitted)",
}


TELEGRAM_WEB_CODE = re.compile(r"tgspace_[A-Za-z0-9_-]{24}")


def _contains_web_code(update: dict[str, Any]) -> bool:
    # Telegram can include the entire bot response in a quoted message. Drop
    # those updates before the SDK logs the raw payload or a model sees it.
    message = update.get("message")
    allowed = (
        isinstance(message, dict)
        and isinstance(message.get("chat"), dict)
        and message["chat"].get("type") == "private"
        and isinstance(message.get("text"), str)
        and binding_command(message["text"])
    )
    values: list[Any] = [update]
    while values:
        value = values.pop()
        if isinstance(value, dict):
            for key, part in value.items():
                if value is message and key == "text" and allowed:
                    if TELEGRAM_WEB_CODE.search(part):
                        return True
                    continue
                values.append(part)
        elif isinstance(value, list):
            values.extend(value)
        elif isinstance(value, str) and (
            TELEGRAM_WEB_CODE.search(value) or BINDING_CODE.search(value)
        ):
            return True
    return False


def _private_command_description(update: dict[str, Any]) -> str | None:
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    chat, text = message.get("chat"), message.get("text")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or not isinstance(text, str)
    ):
        return None
    if re.match(r"^(?:识图并)?收藏我(?:最近的|的(?:第[1-4]张)?)表情", text.strip()):
        return _PRIVATE_STICKER_DESCRIPTION
    words = text.split(maxsplit=1)
    if words and words[0].partition("@")[0] == "/文件到群":
        return _PRIVATE_GROUP_DOCUMENT
    if words and words[0].partition("@")[0] in _PRIVATE_RELAY_COMMANDS:
        return "Telegram private group relay (content omitted)"
    return _PRIVATE_COMMAND_DESCRIPTIONS.get(words[0]) if words else None


class TelegramConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    telegram_bot_token: SecretStr = SecretStr("")


_TOKEN_FORMAT = re.compile(r"[1-9][0-9]*:[A-Za-z0-9_-]+")
_NUMERIC_CHAT_ID = re.compile(r"-?[1-9][0-9]{0,18}")


def _matches_actor_mention(result: object, actor: User) -> bool:
    entities = result.get("entities") if isinstance(result, dict) else None
    first = entities[0] if isinstance(entities, list) and entities else None
    return (
        isinstance(first, dict)
        and first.get("type") == "text_mention"
        and first.get("offset") == 0 and first.get("length") == 1
        and isinstance(first.get("user"), dict)
        and first["user"].get("id") == actor.id
        and first["user"].get("is_bot") is False
    )


def _matches_native_reply(result: object, expected: tuple[str, str]) -> bool:
    kind, unique = expected
    part = result.get(kind) if isinstance(result, dict) else None
    if kind == "photo":
        part = part[-1] if isinstance(part, list) and part else None
    if not isinstance(part, dict):
        return False
    if kind == "dice":
        value = part.get("value")
        return (
            part.get("emoji") == unique and type(value) is int
            and 1 <= value <= 6  # noqa: PLR2004 - native 🎲 range
        )
    return part.get("file_unique_id") == unique


def _numeric_chat_id(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    key = str(value)
    return key if _NUMERIC_CHAT_ID.fullmatch(key) else None


ConnectionErrorCode = Literal[
    "transport_error", "credentials_rejected", "polling_conflict", "upstream_error"
]
# Only methods implemented by the project's platform outbound transports.
_MEDIA_FIELDS = {
    "sendPhoto": "photo",
    "sendVoice": "voice",
    "sendDocument": "document",
    "sendVideo": "video",
    "sendAnimation": "animation",
}
_ALBUM_API = "sendMediaGroup"
_TEXT_API = "sendMessage"
_MAX_ARTIFACT_CAPTION_CHARS = 500
_NAMED_UPLOAD_SIZE = 2
_PACED_APIS = frozenset({_TEXT_API, _ALBUM_API, *_MEDIA_FIELDS})
_CONNECTION_APIS = frozenset({"getMe", "deleteWebhook", "setWebhook", "getUpdates"})


def _connection_failure(method: str, response: Response) -> ConnectionErrorCode | None:
    status = response.status_code
    if status in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}:
        return "credentials_rejected"
    if status == HTTPStatus.CONFLICT and method == "getUpdates":
        return "polling_conflict"
    # Do not decode/store the body: getUpdates may contain private messages.
    if (
        not HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES
        or not response.content
    ):
        return "upstream_error"
    return None


def _immutable_upload(value: object) -> bool:
    # Never replay path-based uploads: the file could change between attempts.
    return type(value) is bytes or (
        type(value) is tuple
        and len(value) == _NAMED_UPLOAD_SIZE
        and type(value[0]) is str
        and type(value[1]) is bytes
    )


def _raise_confirmed_rate_limit(response: Response) -> None:
    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramRateLimitError,
    )
    from src.plugins.yawn_core.platform.telegram_retry_after import (
        parse_telegram_retry_after,
    )

    if retry_after := parse_telegram_retry_after(
        response.status_code, response.content
    ):
        raise TelegramRateLimitError(retry_after)


class Adapter(TelegramAdapter):
    _last_connection_error: ConnectionErrorCode | None = None
    _capture_target: tuple[str, int] | None = None
    _capture_targets: tuple[tuple[str, int], ...] = ()
    _capture_membership_changed = False
    _group_memory_compaction = False

    def __init__(self, driver: Driver, **kwargs: Any) -> None:
        self._outbound_pacers: dict[str, TelegramOutboundPacer] = {}
        self._startup_check_groups: tuple[int, ...] | None = ()
        self._startup_reports: dict[str, tuple[str, str]] = {}
        self._startup_group_roles: dict[str, dict[int, AdminState]] = {}
        self._startup_check_tasks: dict[str, asyncio.Task[None]] = {}
        self._revoked_capture_targets: set[tuple[str, int]] = set()
        try:
            super().__init__(driver, **kwargs)
        except ValidationError:
            # The upstream adapter validates native dotenv before setup() and
            # pydantic's error may include the full invalid input (Bot array
            # or proxy). Do not keep that exception in the traceback chain.
            pass
        else:
            return
        msg = "Telegram 启动配置无效，请检查本机 TELEGRAM_BOTS 和 TELEGRAM_PROXY"
        raise ValueError(msg) from None

    @property
    def last_connection_error(self) -> ConnectionErrorCode | None:
        """Last observed failure since startup, even after recovery."""
        return self._last_connection_error

    def startup_self_check(self, bot_id: str) -> tuple[str, str] | None:
        """Snapshot of fixed startup indicators; never initiates an API call."""
        return self._startup_reports.get(bot_id)

    def _observe_startup_identity(self, bot: Bot, result: object) -> None:
        if not isinstance(result, dict) or bot.self_id in self._startup_reports:
            return
        result_id = result.get("id")
        if (
            type(result_id) is not int
            or result_id <= 0
            or str(result_id) != bot.self_id
        ):
            return
        privacy = privacy_state(result.get("can_read_all_group_messages"))
        groups = self._startup_check_groups
        self._startup_reports[bot.self_id] = (
            privacy,
            "not_configured" if groups == () else "unknown",
        )
        if groups:
            self._startup_check_tasks[bot.self_id] = asyncio.create_task(
                self._record_startup_roles(bot, result_id, groups, privacy)
            )

    async def _record_startup_roles(
        self, bot: Bot, bot_id: int, groups: tuple[int, ...], privacy: str
    ) -> None:
        async def get_role(group_id: int) -> object:
            member = await bot.get_chat_member(chat_id=group_id, user_id=bot_id)
            return member.status if member.user.id == bot_id else None

        roles = await check_group_roles(groups, get_role)
        if roles is not None:
            self._startup_group_roles[bot.self_id] = roles
        self._startup_reports[bot.self_id] = (privacy, aggregate_group_roles(roles))

    async def _cancel_startup_checks(self) -> None:
        for task in self._startup_check_tasks.values():
            task.cancel()
        await asyncio.gather(
            *self._startup_check_tasks.values(), return_exceptions=True
        )
        self._startup_check_tasks.clear()

    def setup(self) -> None:
        # Docker Compose 的 env_file 只注入进程环境。NoneBot 没有本地
        # dotenv 文件时不会把非核心字段放入 driver.config；仅补取适配器的键。
        configured = self.config.model_dump()
        if "telegram_bots" not in configured and (raw := os.getenv("TELEGRAM_BOTS")):
            try:
                self.adapter_config.telegram_bots = TypeAdapter(
                    list[BotConfig]
                ).validate_json(raw)
            except ValidationError:
                msg = "TELEGRAM_BOTS 格式无效，请检查本机配置"
                raise ValueError(msg) from None
            if any(bot.is_webhook for bot in self.adapter_config.telegram_bots):
                msg = "Compose 环境变量简写仅支持 Telegram 轮询，不会启用 webhook"
                raise ValueError(msg)
        # 保留已上线部署的上游数组配置；只在未使用数组时应用单 Bot 简写。
        if not self.adapter_config.telegram_bots:
            settings = TelegramConfig.model_validate(
                {
                    "telegram_bot_token": configured.get(
                        "telegram_bot_token", os.getenv("TELEGRAM_BOT_TOKEN", "")
                    )
                }
            )
            token = settings.telegram_bot_token.get_secret_value().strip()
            if token:
                if not _TOKEN_FORMAT.fullmatch(token):
                    msg = "TELEGRAM_BOT_TOKEN 格式无效，请检查本机配置"
                    raise ValueError(msg)
                self._set_single_bot(configured, token)

        if self.adapter_config.telegram_bots and not isinstance(
            self.driver, HTTPClientMixin
        ):
            msg = "启用 Telegram 需要 HTTP 客户端驱动：在 DRIVER 中追加 +~httpx"
            raise ValueError(msg)
        # 不可在用户指定了代理时悄悄直连；只在 Bot 已启用时读取。
        if (
            self.adapter_config.telegram_bots
            and not self.adapter_config.proxy
            and "telegram_proxy" not in configured
            and "proxy" not in configured
        ):
            self.adapter_config.proxy = os.getenv("TELEGRAM_PROXY") or None
        self._startup_check_groups = parse_self_check_groups(
            configured.get(
                "telegram_self_check_group_ids",
                os.getenv("TELEGRAM_SELF_CHECK_GROUP_IDS"),
            )
        )
        targets = parse_capture_targets(
            configured.get(
                "telegram_group_capture_target",
                os.getenv("TELEGRAM_GROUP_CAPTURE_TARGET"),
            )
        )
        self._capture_target = targets[0] if len(targets) == 1 else None
        self._capture_targets = targets if len(targets) > 1 else ()
        self._group_memory_compaction = (
            str(
                configured.get(
                    "telegram_group_memory_compaction",
                    os.getenv("TELEGRAM_GROUP_MEMORY_COMPACTION", ""),
                )
            )
            == "1"
        )
        if self._startup_check_groups and self.adapter_config.telegram_bots:
            self.driver.on_shutdown(self._cancel_startup_checks)
        super().setup()

    def _set_single_bot(self, configured: dict[str, object], token: str) -> None:
        mode = configured.get(
            "telegram_bot_mode", os.getenv("TELEGRAM_BOT_MODE", "polling")
        )
        if mode not in ("polling", "webhook"):
            msg = "TELEGRAM_BOT_MODE 只支持 polling 和 webhook"
            raise ValueError(msg)
        if mode == "webhook":
            origin = webhook_origin(
                configured.get(
                    "telegram_webhook_url", os.getenv("TELEGRAM_WEBHOOK_URL")
                )
            )
            if not origin or not isinstance(self.driver, ASGIMixin):
                msg = "Telegram Webhook 需要已配置的 HTTPS 源站和 HTTP 服务端驱动"
                raise ValueError(msg)
            self.adapter_config.telegram_webhook_url = origin
        self.adapter_config.telegram_bots = [
            BotConfig(token=token, is_webhook=mode == "webhook")
        ]

    def _configured_capture_targets(self) -> tuple[tuple[str, int], ...]:
        if self._capture_target is not None:
            return (self._capture_target,)
        return self._capture_targets

    def _allow_capture(self, bot: Bot, update: dict[str, Any]) -> bool:
        # Revoke only the exact receiver whose native membership actually changed.
        changed = update.get("my_chat_member")
        if (
            isinstance(changed, dict)
            and isinstance(chat := changed.get("chat"), dict)
            and type(room := chat.get("id")) is int
            and (bot.self_id, room) in self._configured_capture_targets()
        ):
            self._revoked_capture_targets.add((bot.self_id, room))
        msg = update.get("message")
        return (
            isinstance(msg, dict)
            and isinstance(chat := msg.get("chat"), dict)
            and type(room := chat.get("id")) is int
            and chat.get("type") in {"group", "supergroup"}
            and self._has_capture_grant(bot, room)
        )

    def _has_capture_grant(self, bot: Bot, group_id: int) -> bool:
        report = self.startup_self_check(bot.self_id)
        roles = self._startup_group_roles.get(bot.self_id)
        return (
            (bot.self_id, group_id) in self._configured_capture_targets()
            and not self._capture_membership_changed
            and (bot.self_id, group_id) not in self._revoked_capture_targets
            and group_id in (self._startup_check_groups or ())
            and report is not None
            and report[0] == "disabled"
            and (roles.get(group_id) if roles is not None else report[1]) == "admin"
        )

    def allows_group_memory_compaction(self, bot: Bot, group_id: int) -> bool:
        """Raw capture never implies permission to process messages with AI."""
        return self._group_memory_compaction and self._has_capture_grant(bot, group_id)

    def allows_group_dialogue(self, bot: Bot, group_id: int) -> bool:
        return os.getenv(
            "TELEGRAM_GROUP_AGENT_DIALOGUE"
        ) == "1" and self._has_capture_grant(bot, group_id)

    def current_group_agent_targets(self, bot: Bot) -> tuple[int, ...]:
        """Candidate rooms for explicit selection; still require member admission."""
        if bot.adapter is not self:
            return ()
        return tuple(
            room
            for owner, room in self._configured_capture_targets()
            if owner == bot.self_id and self.allows_group_dialogue(bot, room)
        )

    def current_group_agent_target(self, bot: Bot) -> int | None:
        """Resolve implicit private-to-group actions only for one configured room."""
        if bot.adapter is not self:
            return None
        rooms = [
            room
            for owner, room in self._configured_capture_targets()
            if owner == bot.self_id
        ]
        if len(rooms) != 1 or not self.allows_group_dialogue(bot, rooms[0]):
            return None
        return rooms[0]

    def allows_group_context(self, bot: Bot, group_id: int) -> bool:
        return os.getenv(
            "TELEGRAM_GROUP_AGENT_CONTEXT"
        ) == "1" and self.allows_group_dialogue(bot, group_id)

    async def _capture_group(self, bot: Bot, event: Event) -> None:
        if (
            not isinstance(event, GroupMessageEvent)
            or not self._has_capture_grant(bot, event.chat.id)
            or get_plugin_by_module_name("src.plugins.yawn_core.yawn_agent") is None
        ):
            return
        from nonebot_plugin_orm import get_session

        from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.capture import (
            GroupCaptureGrant,
            capture_telegram_group_message,
        )

        ident = int(bot.self_id)
        grant = GroupCaptureGrant(
            ident,
            event.chat.id,
            bot_is_admin=True,
            privacy_disabled=True,
            bot_username=bot.username,
        )
        try:
            async with get_session() as session:
                await capture_telegram_group_message(
                    session, event, bot_id=ident, grant=grant
                )
        except Exception:  # noqa: BLE001 - DB failure must not block Telegram routing
            logger.warning("Telegram 群聊采集失败，已跳过；未记录消息正文")

    async def _Adapter__handle_update(  # noqa: N802 - pinned upstream hook name
        self, bot: Bot, update: dict[str, Any]
    ) -> None:
        # The pinned upstream adapter calls this mangled hook for both polling
        # and webhook before its parser strips media metadata. Only enrolled
        # group capture and metadata-preserving paths bypass the SDK parser.
        if _contains_web_code(update):
            return
        if description := _private_command_description(update):
            try:
                event = (
                    parse_private_attachment_export_update(
                        update,
                        include_stickers=description == _PRIVATE_STICKER_DESCRIPTION,
                        original_only=description in {
                            _PRIVATE_GROUP_DOCUMENT, _PRIVATE_STICKER_DESCRIPTION,
                        },
                    )
                    if description
                    in {
                        _PRIVATE_ATTACHMENT_DESCRIPTION,
                        _PRIVATE_INBOX_DESCRIPTION,
                        _PRIVATE_GROUP_DOCUMENT,
                        _PRIVATE_STICKER_DESCRIPTION,
                    }
                    else Event.parse_event(update)
                )
                if not isinstance(event, PrivateMessageEvent):
                    return
                # Registering a subclass would affect the SDK's global event
                # parser; replace the display function only on this instance.
                object.__setattr__(event, "get_event_description", lambda: description)
            except Exception:  # noqa: BLE001 - don't log input or validation exceptions
                return
            # Bypass the SDK's raw event dump and suppress the standard
            # event description while preserving the typed message for routing.
            await bot.handle_event(event)
            return
        capture_group = self._allow_capture(bot, update)
        if not capture_group and not has_native_media(update):
            await getattr(super(), "_Adapter__handle_update")(bot, update)  # noqa: B009
            return
        try:
            event = parse_media_update(update, group_placeholders=capture_group)
        except Exception:  # noqa: BLE001 - same parse boundary as upstream
            # Invalid inbound payloads can contain user data; never log them.
            return
        if capture_group and isinstance(event, GroupMessageEvent):
            object.__setattr__(
                event,
                "get_event_description",
                lambda: "Telegram group message (content omitted)",
            )
            await self._capture_group(bot, event)
        elif isinstance(event, PrivateMessageEvent):
            object.__setattr__(
                event,
                "get_event_description",
                lambda: "Telegram private media (content omitted)",
            )
        await bot.handle_event(event)

    async def _call_api(self, bot: Bot, api: str, **data: Any) -> Any:
        # The upstream adapter converts snake_case before calling the wire API.
        wire_method = api.split("_", maxsplit=1)[0] + "".join(
            part.capitalize() for part in api.split("_")[1:]
        )
        before_attempt = data.pop("_yawn_private_media_authorization", None)
        chat_id = _numeric_chat_id(data.get("chat_id"))
        if before_attempt is not None and (
            not callable(before_attempt)
            or bot.adapter is not self
            or chat_id is None
            or chat_id.startswith("-")
            or wire_method not in {*_MEDIA_FIELDS, _ALBUM_API}
        ):
            msg = "Invalid guarded Telegram private media target or authorization"
            raise ValueError(msg)
        if wire_method in _PACED_APIS and chat_id is not None:
            return await self._send_paced(
                bot,
                api,
                wire_method,
                chat_id,
                payload=data,
                before_attempt=cast(
                    "Callable[[], Awaitable[bool]] | None", before_attempt
                ),
            )
        if wire_method not in _CONNECTION_APIS:
            return await super()._call_api(bot, api, **data)

        # Webhook startup can propagate out of ASGI lifespan; polling can
        # propagate out of its background task. Neither may carry raw HTTP
        # exception chains, remote descriptions or response bodies there.
        safe_failure: Exception
        try:
            result = await super()._call_api(bot, api, **data)
        except ActionFailed:
            safe_failure = ActionFailed("Telegram connection request rejected")
        except ApiNotAvailable:
            safe_failure = ApiNotAvailable()
        except NetworkError:
            safe_failure = NetworkError("Telegram connection request failed")
        except (ValueError, KeyError, TypeError):
            self._last_connection_error = "upstream_error"
            safe_failure = NetworkError("Invalid Telegram connection response")
        else:
            if wire_method == "getMe":
                self._observe_startup_identity(bot, result)
            return result
        # Raise outside the handlers so there is no retained original context
        # (including for reporters that also inspect suppressed exceptions).
        raise safe_failure from None

    async def send_guarded_group_agent_text(  # noqa: PLR0913 - explicit bound reply
        self,
        bot: Bot,
        *,
        chat_id: int,
        text: str,
        before_attempt: Callable[[], Awaitable[bool]],
        verify_sent_text: bool = False,
        reply_message_id: int | None = None,
        mention_actor: User | None = None,
    ) -> int | None:
        reply: dict[str, Any] = {}
        if mention_actor is not None:
            if (
                mention_actor.is_bot or mention_actor.id <= 0
                or not text.startswith("你 ")
            ):
                msg = "Invalid Telegram mention"
                raise ValueError(msg)
            reply["entities"] = [
                MessageEntity(
                    type="text_mention", offset=0, length=1, user=mention_actor
                )
            ]
        if reply_message_id is not None:
            if type(reply_message_id) is not int or reply_message_id <= 0:
                msg = "Invalid Telegram reply"
                raise ValueError(msg)
            reply["reply_parameters"] = ReplyParameters(
                message_id=reply_message_id, allow_sending_without_reply=False,
            )
        return await self._send_guarded_group(
            bot,
            chat_id,
            "send_message",
            _TEXT_API,
            {
                "text": text,
                "link_preview_options": LinkPreviewOptions(is_disabled=True),
                **reply,
            },
            before_attempt,
            verify_sent_text=verify_sent_text,
        )

    async def send_group_reply_tail(  # noqa: PLR0913 - verified media binding
        self, bot: Bot, *, chat_id: int, kind: str, value: str, unique: str,
        before_attempt: Callable[[], Awaitable[bool]],
    ) -> int | None:
        """Use verified media from the same room, never a model-supplied URL."""
        methods = {
            "photo": ("send_photo", "sendPhoto"),
            "voice": ("send_voice", "sendVoice"),
            "video": ("send_video", "sendVideo"),
            "animation": ("send_animation", "sendAnimation"),
            "dice": ("send_dice", "sendDice"),
        }
        if kind not in methods:
            return None
        if kind == "dice":
            if value != "🎲" or value != unique:
                return None
        elif not all(re.fullmatch(r"[A-Za-z0-9_-]{1,512}", s) for s in (value, unique)):
            return None
        api, method = methods[kind]
        return await self._send_guarded_group(
            bot, chat_id, api, method,
            {"emoji" if kind == "dice" else kind: value}, before_attempt,
            verify_native=(kind, unique),
        )

    async def set_guarded_group_reaction(
        self, bot: Bot, *, chat_id: int, message_id: int, emoji: str | None,
        before_attempt: Callable[[], Awaitable[bool]],
    ) -> bool:
        key = _numeric_chat_id(chat_id)
        if (
            key is None or not key.startswith("-") or bot.adapter is not self
            or type(message_id) is not int or message_id <= 0
            or (emoji is not None and emoji not in set("👍👎❤🔥👏🎉😁"))
        ):
            return False

        async def allowed() -> bool:
            return self.allows_group_dialogue(bot, chat_id) and await before_attempt()

        result = await self._send_paced(
            bot, "set_message_reaction", "setMessageReaction", key,
            payload={
                "chat_id": chat_id, "message_id": message_id,
                "reaction": [ReactionTypeEmoji(emoji=emoji)] if emoji else [],
            },
            before_attempt=allowed,
        )
        return result is True

    async def send_guarded_group_agent_document(
        self,
        bot: Bot,
        *,
        chat_id: int,
        file_id: str,
        before_attempt: Callable[[], Awaitable[bool]],
    ) -> int | None:
        """Resend a Telegram file reference, never a URL, upload or local path."""
        if not isinstance(file_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,512}", file_id
        ):
            msg = "Invalid Telegram document reference"
            raise ValueError(msg)
        return await self._send_guarded_group(
            bot,
            chat_id,
            "send_document",
            "sendDocument",
            {"document": file_id},
            before_attempt,
        )

    async def send_guarded_group_agent_artifact(  # noqa: PLR0913 - artifact transport
        self,
        bot: Bot,
        *,
        chat_id: int,
        name: str,
        data: bytes,
        before_attempt: Callable[[], Awaitable[bool]],
        caption: str = "",
    ) -> int | None:
        """Upload immutable bytes through the same paced group document route."""
        from src.plugins.yawn_core.platform.capabilities import (
            MediaKind,
            platform_capabilities,
        )
        from src.plugins.yawn_core.platform.identity import Platform
        from src.plugins.yawn_core.platform.telegram import _safe_file_name

        limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(
            MediaKind.DOCUMENT
        )
        if (
            _safe_file_name(name) != name
            or type(data) is not bytes or not data
            or limit is None or len(data) > limit
        ):
            msg = "Invalid Telegram generated document upload"
            raise ValueError(msg)
        if caption and (
            len(caption) > _MAX_ARTIFACT_CAPTION_CHARS or not caption.strip()
        ):
            msg = "Invalid Telegram document caption"
            raise ValueError(msg)
        return await self._send_guarded_group(
            bot,
            chat_id,
            "send_document",
            "sendDocument",
            {
                "document": (f"upload0_{name}", data),
                **({"caption": caption} if caption else {}),
            },
            before_attempt, verify_sent_text=bool(caption), verify_document=True,
        )

    async def _send_guarded_group(  # noqa: C901, PLR0913, PLR0917, PLR0911
        self,
        bot: Bot,
        chat_id: int,
        api: str,
        method: str,
        fields: dict[str, Any],
        before_attempt: Callable[[], Awaitable[bool]],
        *,
        verify_sent_text: bool = False,
        verify_document: bool = False,
        verify_native: tuple[str, str] | None = None,
    ) -> int | None:
        key = _numeric_chat_id(chat_id)
        if key is None or not key.startswith("-") or bot.adapter is not self:
            msg = "Invalid Telegram group Agent target"
            raise ValueError(msg)

        async def allowed() -> bool:
            return self.allows_group_dialogue(bot, chat_id) and await before_attempt()

        result = await self._send_paced(
            bot,
            api,
            method,
            key,
            payload={"chat_id": chat_id, **fields},
            before_attempt=allowed,
        )
        chat = result.get("chat") if isinstance(result, dict) else None
        receipt = result.get("message_id") if isinstance(result, dict) else None
        if (target := fields.get("reply_parameters")) is not None:
            quoted = (
                result.get("reply_to_message") if isinstance(result, dict) else None
            )
            if (
                not isinstance(quoted, dict)
                or quoted.get("message_id") != target.message_id
                or not isinstance(quoted.get("chat"), dict)
                or quoted["chat"].get("id") != chat_id
            ):
                return None
        if fields.get("entities") and not _matches_actor_mention(
            result, fields["entities"][0].user
        ):
            return None
        if verify_native and not _matches_native_reply(result, verify_native):
            return None
        if (
            verify_sent_text or verify_document or verify_native
            or fields.get("entities")
        ):
            sender = result.get("from") if isinstance(result, dict) else None
            verify_field = "caption" if "caption" in fields else "text"
            if verify_document:
                document = result.get("document") if isinstance(result, dict) else None
                if not isinstance(document, dict) or not document.get("file_id"):
                    return None
            if (
                not isinstance(sender, dict)
                or sender.get("is_bot") is not True
                or sender.get("id") != int(bot.self_id)
                or (
                    verify_sent_text
                    and result.get(verify_field) != fields.get(verify_field)
                )
                or result.get("sender_chat")
                or result.get("via_bot")
                or any(
                    result.get(field)
                    for field in (
                        "forward_origin",
                        "forward_from",
                        "forward_date",
                        "forward_from_chat",
                        "forward_sender_name",
                    )
                )
            ):
                return None
        if (
            isinstance(chat, dict)
            and chat.get("id") == chat_id
            and chat.get("type") in {"group", "supergroup"}
            and type(receipt) is int
            and receipt > 0
        ):
            return receipt
        return None

    async def send_guarded_private_text(  # noqa: PLR0913 - private transport options
        self,
        bot: Bot,
        *,
        chat_id: int,
        text: str,
        before_attempt: Callable[[], Awaitable[bool]],
        parse_mode: Literal["HTML"] | None = None,
        confidential: bool = False,
    ) -> str:
        """Send only to the specified private chat; never use an unguarded fallback."""
        key = _numeric_chat_id(chat_id)
        if (
            type(chat_id) is not int
            or chat_id <= 0
            or key is None
            or bot.adapter is not self
            or not callable(before_attempt)
            or not text.strip()
            or parse_mode not in (None, "HTML")
            or (confidential and parse_mode is not None)
        ):
            msg = "Invalid guarded Telegram private text target or authorization"
            raise ValueError(msg)
        result = await self._send_paced(
            bot,
            "send_message",
            _TEXT_API,
            key,
            payload={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                "link_preview_options": LinkPreviewOptions(is_disabled=True),
            },
            before_attempt=before_attempt,
            confidential=confidential,
        )
        chat = result.get("chat") if isinstance(result, dict) else None
        message_id = result.get("message_id") if isinstance(result, dict) else None
        if not (
            isinstance(chat, dict)
            and chat.get("type") == "private"
            and type(chat.get("id")) is int
            and chat.get("id") == chat_id
            and type(message_id) is int
            and message_id > 0
        ):
            msg = "Telegram private delivery could not be verified"
            raise NetworkError(msg)
        return str(message_id)

    async def send_guarded_group_agent_sticker(
        self,
        bot: Bot,
        *,
        chat_id: int,
        name: str,
        data: bytes,
        before_attempt: Callable[[], Awaitable[bool]],
    ) -> int | None:
        """Send one local catalog photo/animation, never an arbitrary file ID or URL."""
        key = _numeric_chat_id(chat_id)
        methods = {
            "sticker.png": ("send_photo", "sendPhoto", "photo"),
            "sticker.jpg": ("send_photo", "sendPhoto", "photo"),
            "sticker.jpeg": ("send_photo", "sendPhoto", "photo"),
            "sticker.gif": ("send_animation", "sendAnimation", "animation"),
        }
        if (
            key is None
            or type(chat_id) is not int
            or chat_id >= 0
            or bot.adapter is not self
            or name not in methods
            or type(data) is not bytes
            or not 0 < len(data) <= 10 * 1024 * 1024
        ):
            msg = "Invalid Telegram group sticker upload"
            raise ValueError(msg)
        api, method, field = methods[name]

        async def allowed() -> bool:
            return self.allows_group_dialogue(bot, chat_id) and await before_attempt()

        result = await self._send_paced(
            bot,
            api,
            method,
            key,
            payload={"chat_id": chat_id, field: (f"upload0_{name}", data)},
            before_attempt=allowed,
        )
        chat = result.get("chat") if isinstance(result, dict) else None
        receipt = result.get("message_id") if isinstance(result, dict) else None
        if (
            isinstance(chat, dict)
            and chat.get("id") == chat_id
            and chat.get("type") in {"group", "supergroup"}
            and type(receipt) is int
            and receipt > 0
        ):
            return receipt
        return None

    async def _send_confidential_text(self, bot: Bot, payload: dict[str, Any]) -> Any:
        """The SDK logs sendMessage arguments; this plain-text call must not."""
        from src.plugins.yawn_core.platform.telegram_rate_limit import (
            TelegramRateLimitError,
        )

        config = bot.bot_config
        if config.api_server == "https://api.telegram.org/" and _TOKEN_FORMAT.fullmatch(
            config.token
        ):
            try:
                response = await self.request(
                    Request(
                        "POST",
                        f"{config.api_server}bot{config.token}/sendMessage",
                        proxy=self.adapter_config.proxy,
                        json={
                            "chat_id": payload["chat_id"],
                            "text": payload["text"],
                            "link_preview_options": {"is_disabled": True},
                        },
                    )
                )
                if response.status_code == HTTPStatus.OK:
                    raw = json.loads(response.content or b"{}")
                    if isinstance(raw, dict) and raw.get("ok") is True:
                        return raw.get("result")
            except TelegramRateLimitError:
                raise
            except Exception:  # noqa: BLE001 - never expose the request or response
                pass
        msg = "Telegram private credential delivery failed"
        raise NetworkError(msg) from None

    async def _send_paced(  # noqa: C901, PLR0913 - shared paced send modes
        self,
        bot: Bot,
        api: str,
        wire_method: str,
        chat_id: str,
        *,
        payload: dict[str, Any],
        before_attempt: Callable[[], Awaitable[bool]] | None = None,
        confidential: bool = False,
    ) -> Any:
        # Adapters are registered before NoneBot loads yawn_core. Import
        # platform helpers only once an outbound operation is requested.
        from src.plugins.yawn_core.metrics import record_telegram_outbound
        from src.plugins.yawn_core.platform.identity import (
            ChatIdentity,
            IdentityKind,
            Platform,
        )
        from src.plugins.yawn_core.platform.telegram_rate_limit import (
            TelegramOutboundPacer,
            TelegramRateLimitError,
        )

        pacer = self._outbound_pacers.get(bot.self_id)
        if pacer is None:
            pacer = self._outbound_pacers[bot.self_id] = TelegramOutboundPacer()
        kind = IdentityKind.GROUP if chat_id.startswith("-") else IdentityKind.USER
        chat = ChatIdentity(Platform.TELEGRAM, kind, chat_id)

        units = 1
        album: tuple[BaseModel, ...] = ()
        replay_safe = wire_method == _TEXT_API
        if wire_method == _ALBUM_API:
            from src.plugins.yawn_core.platform.capabilities import (
                platform_capabilities,
            )

            items = payload.get("media")
            item_range = platform_capabilities(Platform.TELEGRAM).album_item_range
            if (
                isinstance(items, (list, tuple))
                and item_range is not None
                and item_range[0] <= len(items) <= item_range[1]
            ):
                units = len(items)
                if all(isinstance(item, BaseModel) for item in items):
                    # The pinned SDK mutates InputMedia.media to attach://… .
                    # Preserve originals and make fresh models for every attempt.
                    album = tuple(item.model_copy(deep=True) for item in items)
                    replay_safe = all(
                        _immutable_upload(getattr(item, "media", None))
                        and (
                            getattr(item, "thumbnail", None) is None
                            or _immutable_upload(getattr(item, "thumbnail", None))
                        )
                        for item in album
                    )
        elif field := _MEDIA_FIELDS.get(wire_method):
            thumb = payload.get("thumbnail")
            replay_safe = _immutable_upload(payload.get(field)) and (
                thumb is None or _immutable_upload(thumb)
            )

        async def attempt() -> Any:
            if confidential:
                return await self._send_confidential_text(bot, payload)
            rate_limit: TelegramRateLimitError
            attempt_payload = (
                {**payload, "media": [item.model_copy(deep=True) for item in album]}
                if album
                else payload
            )
            try:
                return await super(Adapter, self)._call_api(bot, api, **attempt_payload)
            except NetworkError as exc:
                # Upstream wraps transport errors. Never retry uncertain delivery.
                if not isinstance(exc.__cause__, TelegramRateLimitError):
                    raise
                rate_limit = exc.__cause__
            raise rate_limit from None

        try:
            return await pacer.send(
                chat,
                attempt,
                units=units,
                retry=replay_safe,
                before_attempt=before_attempt,
            )
        except TelegramRateLimitError as exc:
            record_telegram_outbound("failed")
            msg = "Telegram sending is temporarily rate-limited"
            raise NetworkError(msg) from exc
        except (ActionFailed, ApiNotAvailable, NetworkError):
            record_telegram_outbound("failed")
            raise

    async def request(self, setup: Request) -> Response:
        # 适配器 b20 请求服务端等待 30 秒，NoneBot 默认读超时也是 30 秒。
        if setup.url.path.endswith("/getUpdates") and isinstance(setup.json, dict):
            server_timeout = str(setup.json.get("timeout", ""))
            if server_timeout.isascii() and server_timeout.isdecimal():
                seconds = int(server_timeout)
                setup.timeout = Timeout(
                    total=DEFAULT_TIMEOUT.total,
                    connect=DEFAULT_TIMEOUT.connect,
                    read=max(30, seconds + 5),
                    close=DEFAULT_TIMEOUT.close,
                )
        method = setup.url.path.rsplit("/", 1)[-1]
        if method in _PACED_APIS:
            response = await super().request(setup)
            payload = setup.json if isinstance(setup.json, dict) else setup.data
            if (
                response.status_code == HTTPStatus.TOO_MANY_REQUESTS
                and isinstance(payload, dict)
                and _numeric_chat_id(payload.get("chat_id"))
            ):
                _raise_confirmed_rate_limit(response)
            return response
        if method not in _CONNECTION_APIS:
            return await super().request(setup)
        try:
            response = await super().request(setup)
        except Exception:
            # Cancellation is a BaseException and must not change the diagnosis.
            self._last_connection_error = "transport_error"
            raise
        if failure := _connection_failure(method, response):
            self._last_connection_error = failure
        return response
