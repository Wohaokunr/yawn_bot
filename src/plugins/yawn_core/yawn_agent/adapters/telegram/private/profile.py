# ruff: noqa: TID252
"""Read or explicitly provision a scoped Telegram private profile."""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import TYPE_CHECKING, Any, TypeVar

from src.plugins.yawn_core.yawn_agent.memory.hygiene import (
    PII_PLACEHOLDER,
    is_sensitive_fact,
    looks_like_instruction,
    scrub_pii,
)
from src.plugins.yawn_core.yawn_agent.private.organizer import (
    PREF_FIELDS,
    parse_clock,
    prefs_view,
    set_chat_prefs,
)
from src.plugins.yawn_core.yawn_agent.private.persona import (
    PersonaEditError,
    apply_scoped_persona_preset,
    scoped_custom_persona_prompt,
)
from src.plugins.yawn_core.yawn_agent.private.store import LIMITS
from src.plugins.yawn_core.yawn_agent.prompts.persona import (
    PERSONA_PRESETS,
    resolve_preset_id,
)
from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_INVALID_ARGS, ToolError

from ..organizer_args import literal_organizer_args

if TYPE_CHECKING:
    from collections.abc import Callable

    from .history import TelegramTextHistoryKey

_MAX_NATIVE_DIGITS = 16
_MAX_CANONICAL_ID = 2**63 - 1
_MAX_PRIVATE_RECORD_BYTES = 32_768
_MAX_PRIVATE_NOTE_CHARS = 240
_RECORD_WRITE_LOCK = Lock()
_RecordResult = TypeVar("_RecordResult")


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivateProfile:
    persona: dict[str, Any]
    preferences: dict[str, Any]


class TelegramReplyLength(Enum):
    BRIEF = "brief"
    DETAILED = "detailed"


@dataclass(frozen=True, slots=True, repr=False)
class TelegramTurnProfile:
    reply_length: TelegramReplyLength | None = None
    persona_prompt: str = ""
    emoji: str = "some"
    call_me: str | None = None


def _reply_length(value: object) -> TelegramReplyLength | None:
    if type(value) is str:
        try:
            return TelegramReplyLength(value)
        except ValueError:
            pass
    return None


def load_telegram_turn_profile(
    root: Path, scope: TelegramTextHistoryKey
) -> TelegramTurnProfile:
    """Read one exact scoped profile and reuse the shared private persona compiler."""
    profile = load_telegram_private_profile(root, scope)
    if profile is None:
        return TelegramTurnProfile()
    return TelegramTurnProfile(
        reply_length=_reply_length(profile.preferences.get("reply_length")),
        persona_prompt=scoped_custom_persona_prompt(profile.persona),
        emoji=_scoped_emoji(profile.preferences.get("emoji")),
        call_me=_scoped_address(profile.preferences.get("call_me")),
    )


class TelegramPrivateRecord(Enum):
    PROFILE = "private_profiles"
    WEB_ALERT = "private_web_alert"
    AGENDA = "private_agendas"
    REMINDERS = "private_reminders"
    COUNTDOWNS = "private_countdowns"
    MOODS = "private_moods"
    TASKS = "private_background_tasks"
    NOTE = "private_notes"
    ORGANIZER_NOTES = "private_organizer_notes"
    SHARED_NOTE = "explicit_group_notes"
    MEMORY_LINK = "memory_link_preferences"


# The v1 agenda can contain 32 imported reminder rows. They are not live QQ
# reminders and must not consume the original organizer's todo quota.
LEGACY_AGENDA_REMINDER_LIMIT = 32

# Preserve the old record allowance for cursors/metadata. Extra space belongs
# only to these four record kinds, not to profiles, standalone memory or tasks.
# Budgets cover even JSON-escaped supplementary characters (12 bytes each):
# 160 per imported agenda title, 300+12 per tagged note, 60 per mood note.
# Scheduled entries also have a normalized rule, six run receipts and grants.
_ORGANIZER_ROW_BYTES = {
    TelegramPrivateRecord.AGENDA: 2304 * (
        LIMITS["todos"] + LEGACY_AGENDA_REMINDER_LIMIT
    ),
    TelegramPrivateRecord.ORGANIZER_NOTES: LIMITS["notes"] * 4096,
    TelegramPrivateRecord.MOODS: LIMITS["moods"] * 1024,
    TelegramPrivateRecord.REMINDERS: LIMITS["reminders"] * 12_288,
}


def _record_limit(kind: TelegramPrivateRecord) -> int:
    return _MAX_PRIVATE_RECORD_BYTES + _ORGANIZER_ROW_BYTES.get(kind, 0)


def _valid_native_id(value: str) -> bool:
    return (
        0 < len(value) <= _MAX_NATIVE_DIGITS
        and value.isascii()
        and value.isdecimal()
        and not value.startswith("0")
    )


def _record_directory(
    root: Path,
    scope: TelegramTextHistoryKey,
    record: TelegramPrivateRecord,
    *,
    create: bool,
) -> Path | None:
    native_id = scope.actor.user.platform_id
    storage_id = scope.actor.storage_user_id
    if (
        not root.is_absolute()
        or not _valid_native_id(str(scope.bot_id))
        or not _valid_native_id(native_id)
        or type(storage_id) is not int
        or storage_id == 0
        or not -_MAX_CANONICAL_ID - 1 <= storage_id <= _MAX_CANONICAL_ID
        or root.resolve(strict=True) != root
    ):
        return None

    directory = root
    for component in ("telegram", record.value, str(scope.bot_id), native_id):
        directory /= component
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return None
    return directory


def _record_bytes(path: Path, kind: TelegramPrivateRecord) -> bytes | None:
    limit = _record_limit(kind)
    if not stat.S_ISREG(path.lstat().st_mode):
        return None
    with path.open("rb") as stream:
        # Use the opened record's actual size, not the largest permitted
        # allocation on each scheduler tick; atomic replacements remain readable.
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
            return None
        raw = stream.read(metadata.st_size + 1)
    return raw if len(raw) == metadata.st_size else None


def _record_filename(scope: TelegramTextHistoryKey) -> str:
    return f"{scope.actor.storage_user_id}.json"


def read_telegram_private_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    record: TelegramPrivateRecord,
) -> dict[str, Any] | None:
    """Read one versioned document for a scope already authorized by the caller."""
    try:
        filename = _record_filename(scope)
        directory = _record_directory(root, scope, record, create=False)
        if directory is None:
            return None
        raw = _record_bytes(directory / filename, record)
        data = json.loads(raw) if raw is not None else None
    except (OSError, ValueError, RuntimeError):
        return None
    if not isinstance(data, dict) or type(data.get("version")) is not int:
        return None
    return data if data["version"] == 1 else None


def load_telegram_private_profile(
    root: Path, scope: TelegramTextHistoryKey
) -> TelegramPrivateProfile | None:
    """Read only the current active scope from a trusted service-owned root.

    The caller must authorize this scope first. Nothing reads the QQ profile
    store, and this helper does not write profiles or feed content to prompts.
    Directory names are internal; no paths or contents are logged on errors.
    """
    data = read_telegram_private_record(root, scope, TelegramPrivateRecord.PROFILE)
    if data is None:
        return None
    persona, preferences = data.get("persona"), data.get("preferences")
    if not isinstance(persona, dict) or not isinstance(preferences, dict):
        return None
    return TelegramPrivateProfile(persona=persona, preferences=preferences)


def _encode_record(fields: dict[str, Any], kind: TelegramPrivateRecord) -> bytes | None:
    payload = json.dumps(
        {**fields, "version": 1},
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return payload if len(payload) <= _record_limit(kind) else None


def _install_new_record(path: Path, payload: bytes) -> bool:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
        # Publish only a complete file and never overwrite a winning writer,
        # a pre-existing record, or a symlink at the target name.
        os.link(temporary, path)
    except OSError:
        return False
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def provision_telegram_private_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    record: TelegramPrivateRecord,
    fields: dict[str, Any],
) -> bool:
    """Install one versioned document, only if absent, in an authorized scope."""
    try:
        filename = _record_filename(scope)
        payload = _encode_record(fields, record)
        if payload is None:
            return False
        directory = _record_directory(root, scope, record, create=True)
        if directory is None:
            return False
        return _install_new_record(directory / filename, payload)
    except (OSError, TypeError, ValueError, RuntimeError):
        return False


def provision_telegram_private_profile(
    root: Path, scope: TelegramTextHistoryKey, profile: TelegramPrivateProfile
) -> bool:
    """Create a profile once for an already authorized private scope.

    The caller supplies an existing trusted service-owned root on a filesystem
    supporting hard links. Nothing invokes this operation on the message path,
    imports a QQ profile, replaces an existing record, or feeds data to models.
    """
    if not isinstance(profile.persona, dict) or not isinstance(
        profile.preferences, dict
    ):
        return False
    return provision_telegram_private_record(
        root,
        scope,
        TelegramPrivateRecord.PROFILE,
        {"persona": profile.persona, "preferences": profile.preferences},
    )


def valid_telegram_private_note(note: object) -> bool:
    """Keep one bounded plain-text line; never save automatic chat history."""
    return (
        isinstance(note, str)
        and 0 < len(note) <= _MAX_PRIVATE_NOTE_CHARS
        and note.isprintable()
        and bool(note.strip())
    )


def private_note_content(note: object) -> str | None:
    """Apply the shared memory hygiene rules to the entire bounded line."""
    if (
        not isinstance(note, str)
        or not valid_telegram_private_note(note)
        or looks_like_instruction(note)
        or is_sensitive_fact(note)
    ):
        return None
    cleaned = scrub_pii(note).strip()
    if cleaned == PII_PLACEHOLDER or not valid_telegram_private_note(cleaned):
        return None
    return cleaned


def load_telegram_private_note(root: Path, scope: TelegramTextHistoryKey) -> str | None:
    """Read and recheck one note, including records saved by older versions."""
    data = read_telegram_private_record(root, scope, TelegramPrivateRecord.NOTE)
    return private_note_content(data.get("note")) if data is not None else None


def _valid_note_root(root: Path) -> bool:
    return root.is_absolute() and root.resolve(strict=True) == root and root.is_dir()


def _replace_private_record(path: Path, payload: bytes) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
        temporary.replace(path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_telegram_private_note(
    root: Path, scope: TelegramTextHistoryKey, note: str | None
) -> bool:
    """Atomically replace or delete just this note under a trusted service root.

    Never follows a target symlink, indexes other scopes, or updates other
    records. Authorization must be checked by the caller for each request.
    """
    try:
        safe_note = private_note_content(note)
        if (note is not None and safe_note is None) or not _valid_note_root(root):
            return False
        try:
            directory = _record_directory(
                root, scope, TelegramPrivateRecord.NOTE, create=note is not None
            )
        except FileNotFoundError:
            return note is None and _valid_note_root(root)
        if directory is None:
            return False
        destination = directory / _record_filename(scope)
        if note is None:
            destination.unlink(missing_ok=True)
        elif (
            payload := _encode_record({"note": safe_note}, TelegramPrivateRecord.NOTE)
        ) is not None:
            _replace_private_record(destination, payload)
        else:
            return False
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def _update_scoped_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    kind: TelegramPrivateRecord,
    initial: dict[str, Any] | None,
    change: Callable[[dict[str, Any]], tuple[dict[str, Any], _RecordResult]],
) -> _RecordResult:
    """Commit one already-authorized record before returning its result."""
    with _RECORD_WRITE_LOCK:
        directory = _record_directory(root, scope, kind, create=True)
        if directory is None:
            msg = "Private record unavailable"
            raise OSError(msg)
        path = directory / _record_filename(scope)
        try:
            raw = _record_bytes(path, kind)
        except FileNotFoundError:
            if initial is None:
                raise
            absent = True
            current = {"version": 1, **initial}
        else:
            absent = False
            current = json.loads(raw) if raw is not None else None
        if (
            not isinstance(current, dict)
            or type(current.get("version")) is not int
            or current["version"] != 1
        ):
            msg = "Invalid private record"
            raise OSError(msg)
        updated, result = change(current)
        payload = _encode_record(updated, kind)
        if payload is None or (absent and not _install_new_record(path, payload)):
            msg = "Could not commit private record"
            raise OSError(msg)
        if not absent:
            _replace_private_record(path, payload)
        return result


def save_login_alert(
    root: Path, key: TelegramTextHistoryKey, mode: str, request: int,
) -> bool:
    """Keep the opted-in alert mode, not devices, IPs or login identifiers."""
    if mode not in {"always", "off"} or request < 1:
        return False

    def save(current: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        previous = current.get("request", 0)
        if type(previous) is not int or previous >= request:
            return current, False
        return {"alert": mode, "request": request}, True

    return _update_scoped_record(root, key, TelegramPrivateRecord.WEB_ALERT, {}, save)


_REPLY_LENGTH_COMMAND = "/回复长度"
_REPLY_LENGTH_CHOICES = {"简短": "short", "详细": "long", "默认": "normal"}
_QQ_LENGTH_TO_TELEGRAM = {"short": "brief", "long": "detailed"}


def is_reply_length_command(text: str) -> bool:
    return text.split(maxsplit=1)[:1] == [_REPLY_LENGTH_COMMAND]


def update_telegram_reply_length(
    root: Path, scope: TelegramTextHistoryKey, text: str, message_id: int
) -> str:
    """Update just one explicit preference, preserving the rest of the profile."""
    tail = text.split(maxsplit=1)[1:]
    choice = tail[0].strip() if tail else ""
    if choice not in _REPLY_LENGTH_CHOICES or message_id < 1:
        return "用法：/回复长度 简短、/回复长度 详细或 /回复长度 默认。"

    def change(record: dict[str, Any]) -> tuple[dict[str, Any], str]:
        prefs = record.get("preferences")
        last = record.get("reply_length_request_id", 0)
        if (
            not isinstance(prefs, dict)
            or not isinstance(record.get("persona"), dict)
            or type(last) is not int or last < 0
        ):
            msg = "Invalid private profile"
            raise OSError(msg)
        if message_id <= last:
            return record, "这条回复长度设置已处理或已过时。"
        selected: dict[str, Any] = {}
        set_chat_prefs(selected, {"reply_length": _REPLY_LENGTH_CHOICES[choice]})
        value = _QQ_LENGTH_TO_TELEGRAM.get(selected["reply_length"])
        updated = dict(prefs)
        if value is None:
            updated.pop("reply_length", None)
        else:
            updated["reply_length"] = value
        return {
            **record,
            "preferences": updated,
            "reply_length_request_id": message_id,
        }, f"已将回复长度设为{choice}。"

    try:
        return _update_scoped_record(
            root, scope, TelegramPrivateRecord.PROFILE,
            {"persona": {}, "preferences": {}}, change,
        )
    except (OSError, TypeError, ValueError, RuntimeError):
        return "暂时无法保存回复长度，请稍后再试。"



_CHAT_PREFS_COMMAND = "/聊天偏好"
_EMOJI_CHOICES = {"不用": "none", "默认": "some", "多用": "lots"}
_EMOJI_LABELS = {value: label for label, value in _EMOJI_CHOICES.items()}
_ADDRESS_LIMIT = 16
_GREETING_FIELDS = {"morning_greeting", "birthday", "checkin_nudge"}
_CHAT_PREFS_USAGE = (
    "用法：/聊天偏好 查看、/聊天偏好 回复长度 简短/详细/默认、"
    "/聊天偏好 表情 不用/默认/多用、"
    "/聊天偏好 称呼 昵称/默认、/聊天偏好 免打扰 HH:MM-HH:MM/关闭、"
    "/聊天偏好 主动消息 开启/关闭、/聊天偏好 主动提议 开启/关闭、"
    "/聊天偏好 早安 HH:MM/关闭、"
    "/聊天偏好 生日 MM-DD/关闭、/聊天偏好 签到提醒 HH:MM/关闭。"
    "组合设置：/聊天偏好 组合 表情 多用；早安 08:00（全部有效才保存）。"
)


def _scoped_emoji(value: object) -> str:
    return value if isinstance(value, str) and value in _EMOJI_LABELS else "some"


def _scoped_address(value: object) -> str | None:
    # Settings are prompt data, not arbitrary instructions or contact details.
    if (
        isinstance(value, str)
        and len(value) <= _ADDRESS_LIMIT
        and private_note_content(value) == value
    ):
        return value
    return None


def _delivery_preferences(scoped: dict[str, Any]) -> dict[str, Any]:
    prefs: dict[str, Any] = {}
    if type(enabled := scoped.get("proactive")) is bool:
        prefs["proactive"] = enabled
    first, last = scoped.get("quiet_start"), scoped.get("quiet_end")
    if isinstance(first, str) and isinstance(last, str):
        try:
            prefs["quiet_start"] = parse_clock(first, "免打扰开始")
            prefs["quiet_end"] = parse_clock(last, "免打扰结束")
        except ToolError:
            prefs.pop("quiet_start", None)
    return prefs


def telegram_offer_snapshot(
    root: Path, profile_root: Path | None, scope: TelegramTextHistoryKey,
) -> dict[str, Any] | None:
    """只在内存中合并同一 Bot 和用户的提醒、偏好与问候时间。"""
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.REMINDERS)
    if record is None or not isinstance(record.get("reminders"), list):
        return None
    profile = (
        read_telegram_private_record(profile_root, scope, TelegramPrivateRecord.PROFILE)
        if profile_root is not None else None
    ) or {}
    prefs = profile.get("preferences") or {}
    record["prefs"] = _delivery_preferences(prefs)
    if type(enabled := prefs.get("offers_enabled")) is bool:
        record.setdefault("offers", {}).setdefault("prefs", {})["enabled"] = enabled
    flags = profile.get("greeting_flags") or {}
    if "last_greeting_at" in flags:
        record.setdefault("flags", {})["last_greeting_at"] = flags["last_greeting_at"]
    return record


def telegram_chat_prefs_view(
    root: Path, scope: TelegramTextHistoryKey, *, full: bool = False,
) -> dict[str, Any]:
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.PROFILE)
    return _record_pref_view(record or {}, full=full)


def _record_pref_view(record: dict[str, Any], *, full: bool) -> dict[str, Any]:
    scoped = record.get("preferences")
    if not isinstance(scoped, dict):
        scoped = {}
    lengths = {value: key for key, value in _QQ_LENGTH_TO_TELEGRAM.items()}
    prefs = {
        "reply_length": lengths.get(
            str(scoped.get("reply_length") or ""), "normal",
        ),
        "emoji": _scoped_emoji(scoped.get("emoji")),
        "call_me": _scoped_address(scoped.get("call_me")),
    }
    view = prefs_view({
        **prefs, **_delivery_preferences(scoped),
        **(telegram_greeting_preferences(record) if full else {}),
    })
    if full:
        if type(enabled := scoped.get("offers_enabled")) is bool:
            view["offers_enabled"] = enabled
        return view
    return {key: view[key] for key in (*prefs, "quiet_hours", "proactive")}


def telegram_greeting_preferences(record: dict[str, Any]) -> dict[str, Any]:
    """Only greet after a native profile opt-in, never from legacy profile data."""
    stored = record.get("greeting_prefs")
    prefs = record.get("preferences")
    if not isinstance(prefs, dict):
        return {}
    selected: dict[str, Any] = {}
    if isinstance(stored, dict) and (
        args := {key: stored[key] for key in _GREETING_FIELDS if key in stored}
    ):
        try:
            set_chat_prefs(selected, args)
        except ToolError:
            selected = {}
    if address := _scoped_address(prefs.get("call_me")):
        selected["call_me"] = address
    return {**selected, **_delivery_preferences(prefs)}


def is_chat_prefs_command(text: str) -> bool:
    return text.split(maxsplit=1)[:1] == [_CHAT_PREFS_COMMAND]


def _changed_pref_sections(
    record: dict[str, Any], args: dict[str, Any], changes: dict[str, Any],
) -> dict[str, Any]:
    sections = {}
    for section, fields in (
        ("preferences", args.keys() - _GREETING_FIELDS),
        ("greeting_prefs", args.keys() & _GREETING_FIELDS),
    ):
        if not fields:
            continue
        existing = record.get(section, {})
        if not isinstance(existing, dict):
            msg = "Invalid scoped preferences"
            raise OSError(msg)
        updated = dict(existing)
        for field in fields:
            if field in changes:
                updated[field] = changes[field]
            else:
                updated.pop(field, None)
        sections[section] = updated
    return sections


def _commit_telegram_chat_pref(  # noqa: C901 - single atomic update and replay validation
    root: Path, scope: TelegramTextHistoryKey, *,
    args: dict[str, Any], message_id: int,
) -> tuple[str, dict[str, Any]]:
    def change(
        record: dict[str, Any],
    ) -> tuple[dict[str, Any], tuple[str, dict[str, Any]]]:
        prefs = record.get("preferences")
        if (
            not args or args.keys() - set(PREF_FIELDS) - {"offers_enabled"}
            or ("offers_enabled" in args and type(args["offers_enabled"]) is not bool)
        ):
            msg = "Invalid preference request"
            raise ValueError(msg)
        cursors = []
        if "reply_length" in args:
            cursors.append("reply_length_request_id")
        if args.keys() - {"reply_length"}:
            cursors.append("chat_prefs_request_id")
        last = [record.get(key, 0) for key in cursors]
        if (
            not isinstance(prefs, dict)
            or not isinstance(record.get("persona"), dict)
            or any(type(value) is not int or value < 0 for value in last)
        ):
            msg = "Invalid private profile"
            raise OSError(msg)
        if message_id <= max(last):
            return record, ("这条聊天偏好设置已处理或已过时。", {})
        # Seed only the live quiet-hours pair for QQ's paired-field validation.
        # Nothing mutates either native section until every requested field passes.
        changes = {
            key: val for key, val in _delivery_preferences(prefs).items()
            if key in {"quiet_start", "quiet_end"}
        }
        if args.keys() & set(PREF_FIELDS):
            set_chat_prefs(changes, args)
        if "offers_enabled" in args:
            changes["offers_enabled"] = args["offers_enabled"]
        if "reply_length" in args:
            length = _QQ_LENGTH_TO_TELEGRAM.get(changes.pop("reply_length"))
            if length is not None:
                changes["reply_length"] = length
        updated_record = {**record, **dict.fromkeys(cursors, message_id)}
        updated_record.update(_changed_pref_sections(record, args, changes))
        return updated_record, ("已保存聊天偏好。", updated_record)

    try:
        return _update_scoped_record(
            root, scope, TelegramPrivateRecord.PROFILE,
            {"persona": {}, "preferences": {}}, change,
        )
    except ToolError as exc:
        return str(exc), {}
    except (OSError, TypeError, ValueError, RuntimeError):
        return "暂时无法保存聊天偏好，请稍后再试。", {}


def save_telegram_chat_pref(
    root: Path, scope: TelegramTextHistoryKey, *, args: dict[str, Any], message_id: int,
) -> str:
    notice, _record = _commit_telegram_chat_pref(
        root, scope, args=args, message_id=message_id,
    )
    return notice


_FULL_PREF_RECEIPT = "附上全部偏好："


def full_pref_receipt_requested(text: str) -> bool:
    return text.startswith(_FULL_PREF_RECEIPT)


def literal_pref_read(text: str) -> bool:
    return literal_organizer_args(
        "chat_prefs", text.removeprefix(_FULL_PREF_RECEIPT),
    ) == {"action": "get"}


def scoped_pref_change_result(
    root: Path, scope: TelegramTextHistoryKey, *,
    args: dict[str, Any], message_id: int, full: bool,
) -> dict[str, Any]:
    notice, record = _commit_telegram_chat_pref(
        root, scope, args=args, message_id=message_id,
    )
    if not record:
        raise ToolError(notice, code=ERROR_INVALID_ARGS)
    if full:
        return {
            "changed": [key for key in (*PREF_FIELDS, "offers_enabled") if key in args],
            "prefs": _record_pref_view(record, full=True),
        }
    return {"changed": list(args), "saved": True}


_TIMED_PREF_FIELDS = {
    "早安": "morning_greeting", "生日": "birthday", "签到提醒": "checkin_nudge",
    "免打扰开始": "quiet_start", "免打扰结束": "quiet_end",
}


def _parse_delivery_command(field: str, value: str) -> dict[str, Any] | None:
    if field in _TIMED_PREF_FIELDS:
        return {_TIMED_PREF_FIELDS[field]: value}
    if field in {"主动提议", "主动消息"} and value in {"开启", "关闭"}:
        key = "proactive" if field == "主动消息" else "offers_enabled"
        return {key: value == "开启"}
    if field == "免打扰":
        if value == "关闭":
            return {"quiet_start": "off", "quiet_end": "off"}
        start, sep, end = value.partition("-")
        if sep and start.strip() and end.strip():
            try:
                return {
                    "quiet_start": parse_clock(start, "免打扰开始"),
                    "quiet_end": parse_clock(end, "免打扰结束"),
                }
            except ToolError:
                return None
    return None


def _chat_pref_change(field: str, value: str) -> dict[str, Any] | None:
    if field == "回复长度" and value in _REPLY_LENGTH_CHOICES:
        return {"reply_length": _REPLY_LENGTH_CHOICES[value]}
    if field == "表情" and value in _EMOJI_CHOICES:
        return {"emoji": _EMOJI_CHOICES[value]}
    if field == "称呼":
        if value == "默认":
            return {"call_me": "off"}
        if _scoped_address(value) is not None:
            return {"call_me": value}
        return None
    return _parse_delivery_command(field, value)


def _selected_chat_prefs(text: str) -> dict[str, Any] | None:
    if not text.isprintable():
        return None
    batch = text.startswith("组合 ")
    parts = re.split("[；;]", text.removeprefix("组合 ")) if batch else [text]
    if batch and not 2 <= len(parts) <= len(PREF_FIELDS):  # noqa: PLR2004
        return None
    args: dict[str, Any] = {}
    for part in parts:
        words = part.split(maxsplit=1)
        if len(words) != 2:  # noqa: PLR2004 - one label and its literal value
            return None
        update = _chat_pref_change(words[0], words[1].strip())
        if not update or args.keys() & update.keys():
            return None
        args.update(update)
    return args


def explicit_telegram_chat_pref_change(text: str) -> dict[str, Any] | None:
    """Bind one atomic change to exactly the fields and values the owner wrote."""
    if not text.isprintable():
        return None
    text = text.removeprefix(_FULL_PREF_RECEIPT)
    if literal := literal_organizer_args("chat_prefs", text):
        if literal.pop("action") != "set":
            return None
        address = literal.get("call_me")
        if address and address.lower() not in {"off", "关", "关闭", "none"} and (
            _scoped_address(address) != address
        ):
            return None
        return literal
    prefix = next(
        (p for p in ("设置我的聊天偏好：", "设置我的聊天偏好:") if text.startswith(p)),
        None,
    )
    if prefix is None:
        return None
    return _selected_chat_prefs(text[len(prefix):].strip())


def handle_telegram_chat_prefs(
    root: Path, scope: TelegramTextHistoryKey, text: str, message_id: int,
) -> str:
    if message_id < 1:
        return _CHAT_PREFS_USAGE
    match text.split(maxsplit=2)[1:]:
        case [] | ["查看"]:
            current = telegram_chat_prefs_view(root, scope, full=True)
            length = {value: label for label, value in _REPLY_LENGTH_CHOICES.items()}
            offers = {True: "开启", False: "关闭", None: "跟随站点"}
            return (
                f"回复长度：{length[current['reply_length']]}；"
                f"表情符号：{_EMOJI_LABELS[current['emoji']]}；"
                f"称呼：{current['call_me'] or '默认'}；"
                f"主动消息：{'允许' if current['proactive'] else '关闭'}；"
                f"主动提议：{offers[current.get('offers_enabled')]}（受主动消息总开关约束）；"
                f"免打扰（北京时间）：{current['quiet_hours'] or '未设置'}；"
                f"早安（北京时间）：{current['morning_greeting'] or '未设置'}；"
                f"生日：{current['birthday'] or '未设置'}；"
                f"签到提醒（北京时间）：{current['checkin_nudge'] or '未设置'}。"
            )
        case [field, value] if (args := _selected_chat_prefs(f"{field} {value}")):
            return save_telegram_chat_pref(
                root, scope, args=args, message_id=message_id,
            )
        case ["称呼", _]:
            return "称呼请填写不含个人联络资料或指令的单行昵称，最多 16 个字。"
    return _CHAT_PREFS_USAGE


_PERSONA_PRESET_COMMAND = "/私聊人设"
_MAX_PRESET_LABEL_LENGTH = 32


def is_persona_preset_command(text: str) -> bool:
    return text.split(maxsplit=1)[:1] == [_PERSONA_PRESET_COMMAND]


def update_telegram_persona_preset(
    root: Path, scope: TelegramTextHistoryKey, text: str, message_id: int,
) -> str:
    tail = text.split(maxsplit=1)[1:]
    choice = tail[0].strip() if tail else ""
    try:
        preset = (
            resolve_preset_id(choice)
            if 0 < len(choice) <= _MAX_PRESET_LABEL_LENGTH else None
        )
    except ValueError:
        preset = None
    if message_id < 1 or (choice != "默认" and preset not in PERSONA_PRESETS):
        options = "、".join(item.label for item in PERSONA_PRESETS.values())
        return f"用法：/私聊人设 模板名，或 /私聊人设 默认。内置模板：{options}。"

    def change(record: dict[str, Any]) -> tuple[dict[str, Any], str]:
        last = record.get("persona_preset_request_id", 0)
        if (
            not isinstance(record.get("preferences"), dict)
            or not isinstance(record.get("persona"), dict)
            or type(last) is not int or last < 0
        ):
            msg = "Invalid private profile"
            raise OSError(msg)
        if message_id <= last:
            return record, "这条私聊人设设置已处理或已过时。"
        apply_scoped_persona_preset(record, preset)
        record["persona_preset_request_id"] = message_id
        label = PERSONA_PRESETS[preset].label if preset is not None else "默认"
        return record, f"已将此处私聊人设设为{label}。只影响你和这个机器人。"

    try:
        return _update_scoped_record(
            root, scope, TelegramPrivateRecord.PROFILE,
            {"persona": {}, "preferences": {}}, change,
        )
    except PersonaEditError as exc:
        return str(exc)
    except (OSError, TypeError, ValueError, RuntimeError):
        return "暂时无法保存私聊人设，请稍后再试。"


def update_telegram_agenda_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    change: Callable[[dict[str, Any]], dict[str, Any]],
) -> bool:
    """Read and replace only the agenda in an already-authorized scope."""
    try:
        return _update_scoped_record(
            root, scope, TelegramPrivateRecord.AGENDA, {"items": []},
            lambda record: (change(record), True),
        )
    except (OSError, TypeError, ValueError, RuntimeError):
        return False


def update_telegram_reminder_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    change: Callable[[dict[str, Any]], _RecordResult],
    *, existing: bool = False,
) -> _RecordResult:
    """Give the original reminder engine its own durable, scoped record."""
    def apply(record: dict[str, Any]) -> tuple[dict[str, Any], _RecordResult]:
        if not isinstance(record.get("reminders"), list) or (
            type(record.get("next_id")) is not int or record["next_id"] < 1
        ):
            msg = "Invalid private reminder record"
            raise OSError(msg)
        return record, change(record)

    return _update_scoped_record(
        root, scope, TelegramPrivateRecord.REMINDERS,
        None if existing else {"next_id": 1, "reminders": []}, apply,
    )

def update_telegram_countdown_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    change: Callable[[dict[str, Any]], _RecordResult],
) -> _RecordResult:
    """Atomically update only the already authorized scope's countdowns."""
    return _update_scoped_record(
        root, scope, TelegramPrivateRecord.COUNTDOWNS,
        {"next_id": 1, "countdowns": []}, lambda record: (record, change(record)),
    )



def update_telegram_mood_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    change: Callable[[dict[str, Any]], _RecordResult],
) -> _RecordResult:
    """Atomically update only the already authorized scope's mood log."""
    return _update_scoped_record(
        root, scope, TelegramPrivateRecord.MOODS,
        {"moods": []}, lambda record: (record, change(record)),
    )



def update_telegram_notes_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    change: Callable[[dict[str, Any]], _RecordResult],
) -> _RecordResult:
    """Update the scoped organizer notebook, not the old private memory note."""
    return _update_scoped_record(
        root, scope, TelegramPrivateRecord.ORGANIZER_NOTES,
        {"next_id": 1, "notes": []}, lambda record: (record, change(record)),
    )



def update_telegram_background_tasks(
    root: Path,
    scope: TelegramTextHistoryKey,
    change: Callable[[dict[str, Any]], _RecordResult],
) -> _RecordResult:
    """Run original task manager operations under this Bot/user binding."""
    def apply(record: dict[str, Any]) -> tuple[dict[str, Any], _RecordResult]:
        if (not isinstance(record.get("tasks"), list) or
            type(record.get("next_id")) is not int or record["next_id"] < 1):
            msg = "Invalid private task record"
            raise OSError(msg)
        return record, change(record)

    return _update_scoped_record(
        root, scope, TelegramPrivateRecord.TASKS, {"next_id": 1, "tasks": []}, apply,
    )
