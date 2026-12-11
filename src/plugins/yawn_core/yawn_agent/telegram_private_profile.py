"""Read or explicitly provision a scoped Telegram private profile."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import TYPE_CHECKING, Any, TypeVar

from .memory_hygiene import (
    PII_PLACEHOLDER,
    is_sensitive_fact,
    looks_like_instruction,
    scrub_pii,
)
from .persona import PERSONA_PRESETS, resolve_preset_id
from .private_organizer import set_chat_prefs
from .private_persona import (
    PersonaEditError,
    apply_scoped_persona_preset,
    scoped_custom_persona_prompt,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .telegram_private_history import TelegramTextHistoryKey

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
    )


class TelegramPrivateRecord(Enum):
    PROFILE = "private_profiles"
    AGENDA = "private_agendas"
    REMINDERS = "private_reminders"
    COUNTDOWNS = "private_countdowns"
    MOODS = "private_moods"
    TASKS = "private_background_tasks"
    NOTE = "private_notes"
    ORGANIZER_NOTES = "private_organizer_notes"
    SHARED_NOTE = "explicit_group_notes"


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


def _record_bytes(path: Path) -> bytes | None:
    metadata = path.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_size > _MAX_PRIVATE_RECORD_BYTES
    ):
        return None
    with path.open("rb") as stream:
        raw = stream.read(_MAX_PRIVATE_RECORD_BYTES + 1)
    return raw if len(raw) <= _MAX_PRIVATE_RECORD_BYTES else None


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
        raw = _record_bytes(directory / filename)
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


def _encode_record(fields: dict[str, Any]) -> bytes | None:
    payload = json.dumps(
        {**fields, "version": 1},
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return payload if len(payload) <= _MAX_PRIVATE_RECORD_BYTES else None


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
        payload = _encode_record(fields)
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
        elif (payload := _encode_record({"note": safe_note})) is not None:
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
    initial: dict[str, Any],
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
            raw = _record_bytes(path)
        except FileNotFoundError:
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
        payload = _encode_record(updated)
        if payload is None or (absent and not _install_new_record(path, payload)):
            msg = "Could not commit private record"
            raise OSError(msg)
        if not absent:
            _replace_private_record(path, payload)
        return result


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
        {"next_id": 1, "reminders": []}, apply,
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
