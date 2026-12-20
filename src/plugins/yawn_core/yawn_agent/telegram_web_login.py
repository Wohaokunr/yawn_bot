"""One-time credentials for the explicitly enrolled Telegram private WebUI."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from src.yawn_runtime import deployment
from src.yawn_telegram_adapter import TELEGRAM_WEB_CODE, Adapter

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from .telegram_private_history import TelegramTextHistoryKey

LOGIN_COMMAND = "/网页登录"
CODE_SECONDS = 300
SESSION_SECONDS = 3600
_ISSUE_INTERVAL = 30
_MAX_SCOPES = 64


def telegram_space_address() -> str | None:
    if (
        os.environ.get("YAWN_TELEGRAM_PRIVATE_WEB_LOGIN") != "1"
        or deployment().yawn_platforms == "qq"
    ):
        return None
    from ..webui.config import BASE_PATH, config  # noqa: TID252
    from .telegram_private_pilot_bootstrap import _settings

    if not config.webui_enabled or not _settings(os.environ).active:
        return None
    raw = config.webui_public_url.strip().rstrip("/")
    try:
        url = urlsplit(raw)
        if (
            url.scheme == "https"
            and url.hostname
            and url.username is None
            and url.password is None
            and url.path == BASE_PATH
            and not url.query
            and not url.fragment
        ):
            return f"{raw}/telegram-space"
    except ValueError:
        pass
    return None


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


@dataclass(slots=True, repr=False)
class _Code:
    owner: TelegramTextHistoryKey
    digest: bytes | None
    issued_at: float
    cancelled: bool = False


@dataclass(slots=True, repr=False)
class _Exit:
    request: int
    until: float
    sessions: frozenset[bytes]
    code: _Code | None
    receipt: int = 0


_EXIT_SECONDS = 120
EXIT_PREVIEW = (
    "仅退出你在此 Bot 的 Telegram「我的空间」网页会话，并使尚未兑换的登录码失效。"
    "不影响 QQ、其他 Bot 或你的聊天资料。两分钟内回复这条预览发送 "
    "/网页登录 确认下线；不回复就不执行。"
)


class TelegramWebLogins:
    """One process, bounded records, no plaintext after delivery."""

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._codes: dict[tuple[int, str], _Code] = {}
        self._exits: dict[TelegramTextHistoryKey, _Exit] = {}
        self._sessions: dict[bytes, tuple[TelegramTextHistoryKey, float]] = {}

    def _remove_expired(self, now: float) -> None:
        self._exits = {k: v for k, v in self._exits.items() if v.until > now}
        self._codes = {
            key: item
            for key, item in self._codes.items()
            if now - item.issued_at < CODE_SECONDS
        }
        self._sessions = {
            key: item for key, item in self._sessions.items() if item[1] > now
        }

    def issue(self, owner: TelegramTextHistoryKey) -> str | None:
        key = (owner.bot_id, owner.actor.user.platform_id)
        with self._lock:
            now = self._clock()
            self._remove_expired(now)
            old = self._codes.get(key)
            if old is not None:
                if now - old.issued_at < _ISSUE_INTERVAL:
                    return None
            elif len(self._codes) >= _MAX_SCOPES:
                return None
            code = f"tgspace_{secrets.token_urlsafe(18)}"
            self._codes[key] = _Code(owner, _digest(code), now)
            return code

    def _take(self, code: str) -> _Code | None:
        if TELEGRAM_WEB_CODE.fullmatch(code) is None:
            return None
        digest = _digest(code)
        with self._lock:
            self._remove_expired(self._clock())
            for entry in self._codes.values():
                if entry.digest is not None and hmac.compare_digest(
                    entry.digest, digest
                ):
                    entry.digest = None
                    return entry
        return None

    def redeem(self, code: str) -> TelegramTextHistoryKey | None:
        entry = self._take(code)
        return entry.owner if entry is not None else None

    async def sign_in(
        self, code: str,
        allowed: Callable[[TelegramTextHistoryKey], Awaitable[bool]],
    ) -> tuple[TelegramTextHistoryKey, str] | None:
        entry = self._take(code)
        if entry is None or not await allowed(entry.owner):
            return None
        owner = entry.owner
        with self._lock:
            now = self._clock()
            self._remove_expired(now)
            # A new code, identity change or confirmed logout during the
            # asynchronous enrollment check must not resurrect the old session.
            if (
                entry.cancelled
                or self._codes.get((owner.bot_id, owner.actor.user.platform_id))
                is not entry
            ):
                return None
            self._sessions = {
                digest: item
                for digest, item in self._sessions.items()
                if item[0] != owner
            }
            if len(self._sessions) >= _MAX_SCOPES:
                self._sessions.pop(next(iter(self._sessions)))
            token = secrets.token_urlsafe(32)
            self._sessions[_digest(token)] = (owner, now + SESSION_SECONDS)
            return owner, token

    def active_count(self, owner: TelegramTextHistoryKey) -> int:
        with self._lock:
            self._remove_expired(self._clock())
            return sum(item[0] == owner for item in self._sessions.values())

    def _snapshot(
        self, owner: TelegramTextHistoryKey,
    ) -> tuple[frozenset[bytes], _Code | None]:
        sessions = frozenset(
            key for key, session in self._sessions.items() if session[0] == owner
        )
        code = self._codes.get((owner.bot_id, owner.actor.user.platform_id))
        if code is None or code.owner != owner or code.cancelled:
            code = None
        return sessions, code

    def preview_exit(self, owner: TelegramTextHistoryKey, request: int) -> bool:
        with self._lock:
            now = self._clock()
            self._remove_expired(now)
            sessions, code = self._snapshot(owner)
            if not sessions and code is None:
                return False
            if owner not in self._exits and len(self._exits) >= _MAX_SCOPES:
                self._exits.pop(next(iter(self._exits)))
            self._exits[owner] = _Exit(request, now + _EXIT_SECONDS, sessions, code)
            return True

    def bind_exit(
        self, owner: TelegramTextHistoryKey, request: int, receipt: int,
    ) -> None:
        with self._lock:
            plan = self._exits.get(owner)
            if plan and plan.request == request and receipt > request:
                plan.receipt = receipt

    def confirm_exit(self, owner: TelegramTextHistoryKey, receipt: int) -> bool:
        with self._lock:
            self._remove_expired(self._clock())
            plan = self._exits.get(owner)
            if not plan or not receipt or plan.receipt != receipt:
                return False
            del self._exits[owner]
            sessions, code = self._snapshot(owner)
            if plan.sessions != sessions or plan.code is not code:
                return False
            for digest in sessions:
                del self._sessions[digest]
            if code is not None:
                code.digest = None
                code.cancelled = True
            return True

    def session_owner(self, token: str) -> TelegramTextHistoryKey | None:
        with self._lock:
            self._remove_expired(self._clock())
            session = self._sessions.get(_digest(token))
            return session[0] if session is not None else None

    def revoke_private_access(self, bot_id: int, user_id: int) -> None:
        """撤销时清除所有旧映射和兑换中的登录码，重新开通不会复用旧会话。"""
        pair = bot_id, str(user_id)

        def belongs(owner: TelegramTextHistoryKey) -> bool:
            return (owner.bot_id, owner.actor.user.platform_id) == pair

        with self._lock:
            self._codes.pop(pair, None)
            self._sessions = {
                key: row for key, row in self._sessions.items() if not belongs(row[0])
            }
            self._exits = {
                key: plan for key, plan in self._exits.items() if not belongs(key)
            }

    def end_session(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(_digest(token), None)


logins = TelegramWebLogins()


def is_login_request(text: str) -> bool:
    return text.split(maxsplit=1)[:1] == [LOGIN_COMMAND]


async def send_telegram_web_code(
    bot: Bot,
    scope: TelegramTextHistoryKey,
    *,
    event: PrivateMessageEvent,
    text: str,
    before_attempt: Callable[[], Awaitable[bool]],
) -> tuple[str, ...] | None:
    from nonebot.adapters.telegram.exception import NetworkError

    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramOutboundAuthorizationError,
        TelegramRateLimitError,
    )

    address = telegram_space_address()
    if (
        address is None
        or str(scope.bot_id) != bot.self_id
        or str(event.from_.id) != scope.actor.user.platform_id
        or event.from_.is_bot or event.chat.id != event.from_.id
        or event.message_id <= 0
        or not isinstance(bot.adapter, Adapter)
        or not await before_attempt()
    ):
        return None

    async def permitted() -> bool:
        return await before_attempt() and telegram_space_address() == address

    if text == LOGIN_COMMAND:
        code = logins.issue(scope)
        text = (
            f"Telegram「我的空间」登录码：\n{code}\n"
            f"5 分钟内有效，只能用一次。请在 {address} 输入，不要转发。"
            if code else "请稍等 30 秒再请求登录码。"
        )
    else:
        from .telegram_web_account import command

        text = command(bot, event, scope, text.removeprefix(LOGIN_COMMAND).strip())
    try:
        receipt = await bot.adapter.send_guarded_private_text(
            bot,
            chat_id=int(scope.actor.user.platform_id),
            text=text,
            before_attempt=permitted,
            confidential=True,
        )
    except (NetworkError, TelegramOutboundAuthorizationError, TelegramRateLimitError):
        return None
    if text == EXIT_PREVIEW:
        logins.bind_exit(scope, event.message_id, int(receipt))
    return (receipt,)
