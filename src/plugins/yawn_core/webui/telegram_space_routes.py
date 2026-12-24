"""Telegram's private My Space; deliberately outside the QQ/admin session API."""

from __future__ import annotations

import asyncio
import hmac
import os
from dataclasses import astuple
from html import escape
from http import HTTPStatus
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect

from src.plugins.yawn_core.data_models.timeutil import beijing_now
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed
from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
    web_account as telegram_web_account,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
    web_login as telegram_web_login,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
    change_telegram_todo_status,
    format_telegram_deadline,
    load_telegram_private_agenda,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agent_identity import (
    resolve_telegram_private_command_actor,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.pilot_bootstrap import (
    _settings,
    telegram_private_agenda_root,
)
from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.sticker_send import (
    telegram_private_sticker_root,
)
from src.plugins.yawn_core.yawn_agent.private.organizer import PRIORITY_LABELS
from src.plugins.yawn_core.yawn_agent.stickers.library import (
    disable_scoped_private_sticker,
    read_scoped_private_stickers,
)
from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

from .auth import (
    clear_login_failures,
    client_key,
    login_allowed,
    record_login_failure,
)
from .config import BASE_PATH

if TYPE_CHECKING:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        TelegramAgendaItem,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.library import Sticker

_SPACE_PATH = f"{BASE_PATH}/telegram-space"
_COOKIE = "yawn_telegram_space"
_TODO_PATH = f"{_SPACE_PATH}/tasks/status"
_DISABLE_STICKER_PATH = f"{_SPACE_PATH}/stickers/disable"
_MAX_FORM_BYTES = 256
_REF_CHARS = 64
_HEADERS = {
    "Cache-Control": "no-store",
    # no-referrer 会令浏览器的同源表单 POST 也发出 Origin: null。
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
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
        "<title>Telegram 我的空间 · YawnBot</title>"
        f'<link rel="stylesheet" href="{BASE_PATH}/telegram-space.css">'
        '<main><header><img alt="" width="32" height="32" '
        f'src="{BASE_PATH}/signal.svg">'
        "YawnBot</header>"
        '<div class="cover"><small>TELEGRAM / MY SPACE</small><h1>我的空间</h1></div>'
        f'{body}<footer><a href="{BASE_PATH}/?login=telegram">返回登录页</a>'
        "仅限当前 Telegram 私聊</footer></main></html>",
        status_code=status,
        headers=_HEADERS,
    )


def _sign_in(message: str = "", status: int = HTTPStatus.OK) -> HTMLResponse:
    return _page(
        f'<p role="status">{escape(message)}</p>'
        "<p>在 Telegram 私聊发送 <code>/网页登录</code>，输入 Bot 发来的一次性码。</p>"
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


async def _form_value(request: Request, field: str) -> str:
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
    return values.get(field, [""])[0].strip()


async def _session_scope(token: str) -> TelegramTextHistoryKey | None:
    scope = telegram_web_login.logins.session_owner(token)
    if scope is None:
        return None
    if not await _scope_is_current(scope):
        telegram_web_login.logins.end_session(token)
        return None
    return telegram_web_login.logins.session_owner(token)


def _task_ref(token: str, task: TelegramAgendaItem) -> str:
    # 将内容与状态绑定到当前会话，浏览器不需要任务编号或聊天身份。
    return hmac.digest(
        token.encode(), f"task\0{astuple(task)}".encode(), "sha256"
    ).hex()


def _agenda_list(token: str, items: tuple[TelegramAgendaItem, ...] | None) -> str:
    if items is None:
        return "<p>暂无可读取的日程。可在私聊发送 <code>/待办 添加 内容</code>。</p>"
    pending, completed = [], []
    for item in items:
        if item.kind == "reminder" and item.done:
            continue
        label = "提醒" if item.kind == "reminder" else PRIORITY_LABELS[item.priority]
        deadline = format_telegram_deadline(item)
        if item.done_at:
            deadline = f" · 完成于 {item.done_at} 北京时间"
        action = ""
        if item.kind == "task":
            verb = "恢复" if item.done else "完成"
            action = (
                f'<form method="post" action="{_TODO_PATH}">'
                f'<button type="submit" name="task" value="{_task_ref(token, item)}">'
                f"{verb}</button></form>"
            )
        (completed if item.done else pending).append(
            f"<li><div><small>{escape(label + deadline)}</small>"
            f"{escape(item.title)}</div>{action}</li>"
        )
    result = f"<ul>{''.join(pending)}</ul>" if pending else "<p>暂无待办或提醒。</p>"
    if completed:
        result += (
            f"<details><summary>已完成 · {len(completed)}</summary>"
            f"<ul>{''.join(completed)}</ul></details>"
        )
    return result


def _sticker_ref(token: str, item: Sticker) -> str:
    # The browser gets a session-bound reference, not IDs, filenames or hashes.
    identity = f"sticker\0{item.sticker_id}\0{item.file_name}\0{item.sha256}"
    return hmac.digest(token.encode(), identity.encode(), "sha256").hex()


def _sticker_list(token: str, items: list[Sticker]) -> str:
    if not items:
        return "<p>此私聊暂无已批准的表情。</p>"
    rows: list[str] = []
    for item in items:
        name = item.name
        if name.isdecimal() or name == item.file_name or "/" in name or "\\" in name:
            name = "未命名表情"
        action = "<span>已停用</span>"
        if item.enabled:
            reference = _sticker_ref(token, item)
            action = (
                f'<form method="post" action="{_DISABLE_STICKER_PATH}">'
                f'<button type="submit" name="sticker" value="{reference}">'
                "停用</button></form>"
            )
        rows.append(f"<li>{escape(name)} {action}</li>")
    return f"<ul>{''.join(rows)}</ul>"


@router.get("")
async def space(request: Request) -> HTMLResponse:
    if telegram_web_login.telegram_space_address() is None:
        return _page("<p>Telegram 网页登录未开放。</p>", HTTPStatus.NOT_FOUND)
    token = request.cookies.get(_COOKIE, "")
    scope = await _session_scope(token)
    if scope is None:
        return _sign_in()
    agenda_root = telegram_private_agenda_root(os.environ)
    agenda = "<p>此私聊尚未启用网页日程。</p>"
    if agenda_root is not None:
        items = await asyncio.to_thread(
            load_telegram_private_agenda, agenda_root, scope
        )
        agenda = _agenda_list(token, items)
    sticker_root = telegram_private_sticker_root(scope)
    stickers = (
        await asyncio.to_thread(
            read_scoped_private_stickers, sticker_root, include_disabled=True
        )
        if sticker_root is not None
        else []
    )
    if await _session_scope(token) != scope:
        return _sign_in()
    return _page(
        f"<h2>我的日程</h2>{agenda}"
        f"<h2>我的私聊表情</h2>{_sticker_list(token, stickers)}"
        f'<form method="post" action="{_SPACE_PATH}/logout">'
        '<button type="submit">退出 Telegram 空间</button></form>'
    )


def _action_status(message: str, status: HTTPStatus) -> HTMLResponse:
    return _page(
        f'<p>{escape(message)}</p><a href="{_SPACE_PATH}">返回我的空间</a>', status
    )


async def _authorized_action(
    request: Request, field: str,
) -> Response | tuple[str, TelegramTextHistoryKey, str]:
    address = telegram_web_login.telegram_space_address()
    if address is None:
        return _page("<p>Telegram 网页登录未开放。</p>", HTTPStatus.NOT_FOUND)
    if not _check_origin(request, address):
        return _action_status("请从我的空间重新提交。", HTTPStatus.FORBIDDEN)
    token = request.cookies.get(_COOKIE, "")
    reference = await _form_value(request, field)
    scope = await _session_scope(token)
    if scope is None:
        return _sign_in("请重新登录。", HTTPStatus.UNAUTHORIZED)
    if len(reference) != _REF_CHARS:
        return _action_status("操作已失效，请刷新。", HTTPStatus.NOT_FOUND)
    return token, scope, reference


@router.post("/tasks/status")
async def change_task_status(request: Request) -> Response:
    action = await _authorized_action(request, "task")
    if isinstance(action, Response):
        return action
    token, scope, reference = action
    root = telegram_private_agenda_root(os.environ)
    items = (
        await asyncio.to_thread(load_telegram_private_agenda, root, scope)
        if root
        else ()
    )
    task = next(
        (
            row
            for row in items or ()
            if row.kind == "task" and _task_ref(token, row) == reference
        ),
        None,
    )
    if root is None or task is None:
        return _action_status("待办已变化，请刷新。", HTTPStatus.CONFLICT)
    if await _session_scope(token) != scope:
        return _sign_in("请重新登录。", HTTPStatus.UNAUTHORIZED)
    try:
        await asyncio.to_thread(
            change_telegram_todo_status, root, scope, beijing_now(), task
        )
    except ToolError as exc:
        return _action_status(str(exc), HTTPStatus.CONFLICT)
    return RedirectResponse(
        _SPACE_PATH, status_code=HTTPStatus.SEE_OTHER, headers=_HEADERS
    )


@router.post("/stickers/disable")
async def disable_sticker(request: Request) -> Response:
    action = await _authorized_action(request, "sticker")
    if isinstance(action, Response):
        return action
    token, scope, reference = action
    root = telegram_private_sticker_root(scope)
    rows = (
        await asyncio.to_thread(read_scoped_private_stickers, root)
        if root is not None
        else []
    )
    item = next((row for row in rows if _sticker_ref(token, row) == reference), None)
    if item is None or root is None:
        return _action_status("没有可停用的这个表情。", HTTPStatus.NOT_FOUND)
    if await _session_scope(token) != scope:
        return _sign_in("请重新登录。", HTTPStatus.UNAUTHORIZED)
    return (
        RedirectResponse(
            _SPACE_PATH, status_code=HTTPStatus.SEE_OTHER, headers=_HEADERS
        )
        if await asyncio.to_thread(disable_scoped_private_sticker, root, item)
        else _action_status("暂时不能停用此表情，请刷新重试。", HTTPStatus.CONFLICT)
    )


@router.post("")
async def sign_in(request: Request) -> Response:
    address = telegram_web_login.telegram_space_address()
    if address is None:
        return _page("<p>Telegram 网页登录未开放。</p>", HTTPStatus.NOT_FOUND)
    if not _check_origin(request, address):
        return _sign_in("请从这个页面重新提交。", HTTPStatus.FORBIDDEN)
    key = f"telegram-space:{client_key(request)}"
    code = await _form_value(request, "code")
    if not login_allowed(key):
        return _sign_in("尝试次数过多，请几分钟后再试。", HTTPStatus.TOO_MANY_REQUESTS)
    login = await telegram_web_login.logins.sign_in(code, _scope_is_current)
    if login is None:
        record_login_failure(key)
        return _sign_in(
            "登录码无效、已过期或已使用。请在私聊重新获取。", HTTPStatus.UNAUTHORIZED
        )
    clear_login_failures(key)
    telegram_web_login.logins.end_session(request.cookies.get(_COOKIE, ""))
    scope, token = login
    response = RedirectResponse(
        _SPACE_PATH, status_code=HTTPStatus.SEE_OTHER, headers=_HEADERS,
        background=BackgroundTask(
            telegram_web_account.notify_login, scope, _scope_is_current,
        ),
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
