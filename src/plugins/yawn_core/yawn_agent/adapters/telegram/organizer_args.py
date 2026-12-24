# ruff: noqa: TID252
"""Explicit private input for legal QQ arguments that natural labels can't quote."""

from __future__ import annotations

import json
from typing import Any

from ...private.organizer import PREF_FIELDS
from ...tools.args import ToolError, validate_tool_arguments

# These four owner-only leaves, not the complete Agent catalog. Shape checks
# prevent an ignored parameter from appearing to narrow a read or a write.
_NOTE_QUERY = {"keyword", "tag", "limit"}
_ID = {"id"}
_FIELDS: dict[str, dict[str, set[str]]] = {
    "notes": {
        "add": {"content", "tag"}, "list": _NOTE_QUERY, "search": _NOTE_QUERY,
        "pin": _ID, "unpin": _ID, "delete": _ID,
    },
    "todos": {
        "add": {"content", "due", "priority"}, "list": {"include_done", "limit"},
        "done": _ID, "undo": _ID, "delete": _ID, "clear_done": set(),
    },
    "mood": {"log": {"score", "note"}, "history": {"days"}},
    "chat_prefs": {"get": set(), "set": set(PREF_FIELDS)},
}
_REQUIRED = {
    "add": "content", "done": "id", "undo": "id", "delete": "id",
    "pin": "id", "unpin": "id", "log": "score",
}
_MAX_REQUEST = 4096


def valid_organizer_text(text: str) -> bool:
    """QQ organizer bodies can contain literal newlines/tabs, not other controls."""
    return all(char.isprintable() or char in "\n\t" for char in text)


def _literal_fields(name: str, pairs: object) -> dict[str, Any] | None:
    if not isinstance(pairs, tuple):
        return None
    raw = dict(pairs)
    if len(raw) != len(pairs) or any(
        type(v) not in {bool, str, int} for v in raw.values()
    ):
        return None
    action = raw.get("action")
    if not isinstance(action, str):
        return None
    allowed = _FIELDS[name].get(action)
    fields = raw.keys() - {"action"}
    if (
        allowed is None or fields - allowed
        or (action in _REQUIRED and _REQUIRED[action] not in fields)
        or (action == "set" and not fields)
        or (action == "search" and not fields & {"keyword", "tag"})
    ):
        return None
    return raw


def literal_organizer_args(name: str, text: str) -> dict[str, Any] | None:
    prefix = f"用原工具 {name}："
    if name not in _FIELDS or not text.startswith(prefix) or len(text) > _MAX_REQUEST:
        return None
    from ...private.tools import TOOLS_BY_NAME

    try:
        pairs = json.loads(text[len(prefix):], object_pairs_hook=tuple)
        raw = _literal_fields(name, pairs)
        if raw is None:
            return None
        original = TOOLS_BY_NAME[name]
        args = validate_tool_arguments(
            name, original.properties, original.required, raw,
        )
    except (TypeError, ValueError, RecursionError, ToolError):
        return None
    # No guessed/coerced values. QQ still validates the business operation
    # and applies its own content hygiene inside the actual organizer.
    return args if all(
        type(val) is type(raw[key]) and val == raw[key]
        and (not isinstance(val, str) or valid_organizer_text(val))
        for key, val in args.items()
    ) else None
