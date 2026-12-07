"""Telegram's private My Space; deliberately outside the QQ/admin session API."""

from __future__ import annotations

import asyncio
import os
from html import escape
from http import HTTPStatus
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import ClientDisconnect

from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed
from src.plugins.yawn_core.yawn_agent import telegram_web_login
from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
    format_telegram_private_agenda,
)
from src.plugins.yawn_core.yawn_agent.telegram_private_agent_identity import (
    resolve_telegram_private_command_actor,
)
from src.plugins.yawn_core.yawn_agent.telegram_private_pilot_bootstrap import (
    _configured_private_root,
    _settings,
)

from .auth import (
    clear_login_failures,
    client_key,
    login_allowed,
    record_login_failure,
)
from .config import BASE_PATH

if TYPE_CHECKING:
    from src.plugins.yawn_core.yawn_agent.telegram_private_history import (
        TelegramTextHistoryKey,
    )

_SPACE_PATH = f"{BASE_PATH}/telegram-space"
_COOKIE = "yawn_telegram_space"
_MAX_FORM_BYTES = 256
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
}
router = APIRouter(prefix=_SPACE_PATH, include_in_schema=False)


async def _scope_is_current(scope: TelegramTextHistoryKey) -> bool:
    if telegram_web_login.telegram_space_address() is None:
        return False
    settings = _settings(os.environ)
    user = scope.actor.user
    bot_id, user_id = str(scope.bot_id), user.platform_id
    if not (
        settings.active
        and settings.enrollment is not None
        and (bot_id, user_id) in settings.allowed_bot_users
        and settings.permits_mapping(bot_id, user_id, scope.actor)
    ):
        return False
    try:
        async with get_session() as db:
            if not await telegram_private_allowed(db, scope.bot_id, int(user_id)):
                return False
            current = await resolve_telegram_private_command_actor(
                CommandActor(user, user), db
            )
    except SQLAlchemyError:
        return False
    return (
        current == scope.actor
        and settings == _settings(os.environ)
        and telegram_web_login.telegram_space_address() is not None
    )


def _page(body: str, status: int = HTTPStatus.OK) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang=zh-CN><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        "<title>Telegram 我的空间</title><main><h1>Telegram · 我的空间</h1>"
        f"{body}</main></html>",
        status_code=status,
        headers=_HEADERS,
    )


def _sign_in(message: str = "", status: int = HTTPStatus.OK) -> HTMLResponse:
    return _page(
        f'<p role="status">{escape(message)}</p>'
        "<p>在 Telegram 私聊中发送 /网页登录，再输入 Bot 私发的一次性码。</p>"
        f'<form method="post" action="{_SPACE_PATH}">'
        '<label for="code">一次性码</label> '
        '<input id="code" name="code" type="password" maxlength="32" '
        'autocomplete="one-time-code" autocapitalize="none" required> '
        '<button type="submit">登录</button></form>',
        status,
    )


def _check_origin(request: Request, address: str) -> bool:
    url = urlsplit(address)
    return request.headers.get("origin") == f"{url.scheme}://{url.netloc}"


async def _read_code(request: Request) -> str:
    if request.headers.get("content-type", "").split(";")[0].lower() != (
        "application/x-www-form-urlencoded"
    ):
        return ""
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > _MAX_FORM_BYTES:
                return ""
            body.extend(chunk)
        values = parse_qs(
            body.decode("ascii"), max_num_fields=1, strict_parsing=True, errors="strict"
        )
    except (ValueError, ClientDisconnect):
        return ""
    return values.get("code", [""])[0].strip()


@router.get("")
async def space(request: Request) -> HTMLResponse:
    if telegram_web_login.telegram_space_address() is None:
        return _page("<p>Telegram 网页登录未开放。</p>", HTTPStatus.NOT_FOUND)
    token = request.cookies.get(_COOKIE, "")
    scope = telegram_web_login.logins.session_owner(token)
    if scope is None or not await _scope_is_current(scope):
        telegram_web_login.logins.end_session(token)
        return _sign_in()
    root = _configured_private_root(
        os.environ, "YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT"
    )
    agenda = "此私聊尚未启用网页日程。"
    if root is not None:
        agenda = await asyncio.to_thread(format_telegram_private_agenda, root, scope)
        if not await _scope_is_current(scope):
            telegram_web_login.logins.end_session(token)
            return _sign_in()
    return _page(
        "<p>已登录你的 Telegram 私聊空间。</p><h2>我的日程</h2>"
        f"<pre>{escape(agenda)}</pre>"
        f'<form method="post" action="{_SPACE_PATH}/logout">'
        '<button type="submit">退出 Telegram 空间</button></form>'
    )


@router.post("")
async def sign_in(request: Request) -> Response:
    address = telegram_web_login.telegram_space_address()
    if address is None:
        return _page("<p>Telegram 网页登录未开放。</p>", HTTPStatus.NOT_FOUND)
    if not _check_origin(request, address):
        return _sign_in("请从这个页面重新提交。", HTTPStatus.FORBIDDEN)
    key = f"telegram-space:{client_key(request)}"
    code = await _read_code(request)
    if not login_allowed(key):
        return _sign_in("尝试次数过多，请几分钟后再试。", HTTPStatus.TOO_MANY_REQUESTS)
    scope = telegram_web_login.logins.redeem(code)
    if scope is None or not await _scope_is_current(scope):
        record_login_failure(key)
        return _sign_in(
            "登录码无效、已过期或已使用。请在私聊重新获取。", HTTPStatus.UNAUTHORIZED
        )
    clear_login_failures(key)
    telegram_web_login.logins.end_session(request.cookies.get(_COOKIE, ""))
    token = telegram_web_login.logins.start_session(scope)
    response = RedirectResponse(
        _SPACE_PATH, status_code=HTTPStatus.SEE_OTHER, headers=_HEADERS
    )
    response.set_cookie(
        _COOKIE,
        token,
        max_age=telegram_web_login.SESSION_SECONDS,
        path=_SPACE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )
    return response


@router.post("/logout")
async def sign_out(request: Request) -> Response:
    address = telegram_web_login.telegram_space_address()
    if address is None:
        return _page("<p>Telegram 网页登录未开放。</p>", HTTPStatus.NOT_FOUND)
    if not _check_origin(request, address):
        return _sign_in("请从这个页面重新提交。", HTTPStatus.FORBIDDEN)
    telegram_web_login.logins.end_session(request.cookies.get(_COOKIE, ""))
    response = RedirectResponse(
        _SPACE_PATH, status_code=HTTPStatus.SEE_OTHER, headers=_HEADERS
    )
    response.delete_cookie(
        _COOKIE, path=_SPACE_PATH, secure=True, httponly=True, samesite="strict"
    )
    return response
