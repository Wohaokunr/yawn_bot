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

from src.yawn_telegram_adapter import TELEGRAM_WEB_CODE, Adapter

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from .telegram_private_history import TelegramTextHistoryKey

LOGIN_COMMAND = "/网页登录"
CODE_SECONDS = 300
SESSION_SECONDS = 3600
_ISSUE_INTERVAL = 30
_MAX_SCOPES = 64


def telegram_space_address() -> str | None:
    if os.environ.get("YAWN_TELEGRAM_PRIVATE_WEB_LOGIN") != "1":
        return None
    from ..webui.config import BASE_PATH, config  # noqa: TID252

    if not config.webui_enabled:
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


class TelegramWebLogins:
    """One process, bounded records, no plaintext after delivery."""

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._codes: dict[tuple[int, str], _Code] = {}
        self._sessions: dict[bytes, tuple[TelegramTextHistoryKey, float]] = {}

    def _remove_expired(self, now: float) -> None:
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

    def redeem(self, code: str) -> TelegramTextHistoryKey | None:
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
                    return entry.owner
        return None

    def start_session(self, owner: TelegramTextHistoryKey) -> str:
        with self._lock:
            now = self._clock()
            self._remove_expired(now)
            self._sessions = {
                digest: item
                for digest, item in self._sessions.items()
                if item[0] != owner
            }
            if len(self._sessions) >= _MAX_SCOPES:
                self._sessions.pop(next(iter(self._sessions)))
            token = secrets.token_urlsafe(32)
            self._sessions[_digest(token)] = (owner, now + SESSION_SECONDS)
            return token

    def session_owner(self, token: str) -> TelegramTextHistoryKey | None:
        with self._lock:
            self._remove_expired(self._clock())
            session = self._sessions.get(_digest(token))
            return session[0] if session is not None else None

    def end_session(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(_digest(token), None)


logins = TelegramWebLogins()


async def send_telegram_web_code(
    bot: Bot,
    scope: TelegramTextHistoryKey,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
) -> tuple[str, ...] | None:
    from nonebot.adapters.telegram.exception import NetworkError

    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramOutboundAuthorizationError,
    )

    address = telegram_space_address()
    if (
        address is None
        or str(scope.bot_id) != bot.self_id
        or not isinstance(bot.adapter, Adapter)
        or not await before_attempt()
    ):
        return None

    async def permitted() -> bool:
        return await before_attempt() and telegram_space_address() == address

    code = logins.issue(scope)
    if code is None:
        text = "请稍等 30 秒再请求登录码。"
    else:
        text = (
            f"Telegram「我的空间」登录码：\n{code}\n"
            f"5 分钟内有效，只能用一次。请在 {address} 输入，不要转发。"
        )
    try:
        return (
            await bot.adapter.send_guarded_private_text(
                bot,
                chat_id=int(scope.actor.user.platform_id),
                text=text,
                before_attempt=permitted,
                confidential=True,
            ),
        )
    except (NetworkError, TelegramOutboundAuthorizationError):
        return None
