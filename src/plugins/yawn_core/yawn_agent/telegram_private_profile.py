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
from typing import TYPE_CHECKING, Any

from .memory_hygiene import (
    PII_PLACEHOLDER,
    is_sensitive_fact,
    looks_like_instruction,
    scrub_pii,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .telegram_private_history import TelegramTextHistoryKey

_MAX_NATIVE_DIGITS = 16
_MAX_CANONICAL_ID = 2**63 - 1
_MAX_PRIVATE_RECORD_BYTES = 32_768
_MAX_PRIVATE_NOTE_CHARS = 240
_AGENDA_WRITE_LOCK = Lock()


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivateProfile:
    persona: dict[str, Any]
    preferences: dict[str, Any]


class TelegramReplyLength(Enum):
    BRIEF = "brief"
    DETAILED = "detailed"


def load_telegram_reply_length(
    root: Path, scope: TelegramTextHistoryKey
) -> TelegramReplyLength | None:
    """Project only the known reply length; never export free-text profiles."""
    profile = load_telegram_private_profile(root, scope)
    if profile is None:
        return None
    value = profile.preferences.get("reply_length")
    if type(value) is not str:
        return None
    try:
        return TelegramReplyLength(value)
    except ValueError:
        return None


class TelegramPrivateRecord(Enum):
    PROFILE = "private_profiles"
    AGENDA = "private_agendas"
    NOTE = "private_notes"
    REMINDER_CLAIM = "private_reminder_claims"
    REMINDER_RECEIPT = "private_reminder_receipts"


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


def _record_filename(
    scope: TelegramTextHistoryKey,
    record: TelegramPrivateRecord,
    reminder_item_id: int | None,
) -> str:
    if record in (
        TelegramPrivateRecord.REMINDER_CLAIM,
        TelegramPrivateRecord.REMINDER_RECEIPT,
    ):
        if type(reminder_item_id) is not int or not 0 < reminder_item_id < 2**31:
            msg = "Missing or invalid reminder item ID"
            raise ValueError(msg)
        return f"{scope.actor.storage_user_id}-{reminder_item_id}.json"
    if reminder_item_id is not None:
        msg = "Reminder item ID is only valid for reminder records"
        raise ValueError(msg)
    return f"{scope.actor.storage_user_id}.json"


def read_telegram_private_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    record: TelegramPrivateRecord,
    *,
    reminder_item_id: int | None = None,
) -> dict[str, Any] | None:
    """Read one versioned document for a scope already authorized by the caller."""
    try:
        filename = _record_filename(scope, record, reminder_item_id)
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
    *,
    reminder_item_id: int | None = None,
) -> bool:
    """Install one versioned document, only if absent, in an authorized scope."""
    try:
        filename = _record_filename(scope, record, reminder_item_id)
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
        destination = directory / _record_filename(
            scope, TelegramPrivateRecord.NOTE, None
        )
        if note is None:
            destination.unlink(missing_ok=True)
        elif (payload := _encode_record({"note": safe_note})) is not None:
            _replace_private_record(destination, payload)
        else:
            return False
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def update_telegram_agenda_record(
    root: Path,
    scope: TelegramTextHistoryKey,
    change: Callable[[dict[str, Any]], dict[str, Any]],
) -> bool:
    """Read and replace an agenda atomically, without touching other record types.

    The caller has checked the live Telegram scope. A missing record may be
    initialized; a malformed or unsupported existing record stays untouched.
    """
    record = TelegramPrivateRecord.AGENDA
    try:
        with _AGENDA_WRITE_LOCK:
            directory = _record_directory(root, scope, record, create=True)
            if directory is None:
                return False
            path = directory / _record_filename(scope, record, None)
            try:
                raw = _record_bytes(path)
            except FileNotFoundError:
                current = {"version": 1, "items": []}
                payload = _encode_record(change(current))
                return payload is not None and _install_new_record(path, payload)
            current = json.loads(raw) if raw is not None else None
            if (
                not isinstance(current, dict)
                or type(current.get("version")) is not int
                or current["version"] != 1
            ):
                return False
            payload = _encode_record(change(current))
            if payload is None:
                return False
            _replace_private_record(path, payload)
    except (OSError, TypeError, ValueError, RuntimeError):
        return False
    return True
