"""Render a conservative Markdown block subset into Telegram-safe HTML."""

from __future__ import annotations

import re
from html import escape

from .capabilities import platform_capabilities
from .identity import Platform

_FIRST_PRINTABLE_ASCII = 0x20
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+)$")
_BULLET = re.compile(r"^[-+*][ \t]+(.+)$")
_QUOTE = re.compile(r"^>[ \t]?(.*)$")
_FENCE = re.compile(r"^(`{3,}|~{3,})[ \t]*(?:[A-Za-z0-9_+-]{1,32})?[ \t]*$")
_FENCE_PREFIX = re.compile(r"^[ 	]*(?:`{3,}|~{3,})")


def telegram_markdown_blocks_html(text: str) -> str | None:
    """Return one HTML fragment, or None so callers can send plain chunks.

    Handles headings, flat bullet/ordered lists, quotes and fenced code.
    Inline Markdown and user-provided HTML are always literal, including hrefs.
    Never cut a fence or HTML element to fit; no network I/O or rendering side
    effects. The function does not turn on HTML parsing in existing sends.
    """
    limit = platform_capabilities(Platform.TELEGRAM).max_text_utf16_units
    if limit is None or not text.strip() or len(text) > limit:
        return None
    try:
        units = len(text.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        return None
    if units > limit or any(
        ord(c) < _FIRST_PRINTABLE_ASCII and c not in "\r\n\t" for c in text
    ):
        return None
    return _render_blocks(text)


def _render_blocks(text: str) -> str | None:
    output: list[str] = []
    fence = ""
    code: list[str] = []
    quote: list[str] = []

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if fence:
            stripped = line.rstrip(" \t")
            if stripped.startswith(fence) and stripped.rstrip(fence[0]) == "":
                if any(fragment.strip() for fragment in code):
                    output.append(
                        "<pre>" + escape("\n".join(code), quote=False) + "</pre>"
                    )
                else:
                    return None
                fence = ""
                code.clear()
            else:
                code.append(line)
            continue
        quoted = _QUOTE.fullmatch(line)
        if quoted is not None:
            quote.append(quoted[1])
            continue
        _flush_quote(quote, output)
        opening = _FENCE.fullmatch(line)
        if opening is not None:
            fence = opening[1]
        elif _FENCE_PREFIX.match(line):
            return None
        else:
            output.append(_render_line(line))

    if fence:
        return None
    _flush_quote(quote, output)
    return "\n".join(output)


def _flush_quote(quote: list[str], output: list[str]) -> None:
    if quote:
        content = escape("\n".join(quote), quote=False)
        output.append(
            f"<blockquote>{content}</blockquote>"
            if content.strip()
            else "\n".join("&gt;" for _ in quote)
        )
        quote.clear()


def _render_line(line: str) -> str:
    heading = _HEADING.fullmatch(line)
    if heading and heading[1].strip():
        return "<b>" + escape(heading[1], quote=False) + "</b>"
    bullet = _BULLET.fullmatch(line)
    if bullet and bullet[1].strip():
        return "• " + escape(bullet[1], quote=False)
    return escape(line, quote=False)
