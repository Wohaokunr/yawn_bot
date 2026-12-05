"""Render a conservative Markdown block subset into Telegram-safe HTML."""

from __future__ import annotations

import re
from html import escape
from urllib.parse import urlsplit

from .capabilities import platform_capabilities
from .identity import Platform

_FIRST_PRINTABLE_ASCII = 0x20
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+)$")
_BULLET = re.compile(r"^[-+*][ \t]+(.+)$")
_QUOTE = re.compile(r"^>[ \t]?(.*)$")
_FENCE = re.compile(r"^(`{3,}|~{3,})[ \t]*(?:[A-Za-z0-9_+-]{1,32})?[ \t]*$")
_FENCE_PREFIX = re.compile(r"^[ 	]*(?:`{3,}|~{3,})")

_INLINE_LINK = re.compile(
    r"""(?<![!\[\\])\[([^\[\]\n]{1,120})\]\((https://[^\s()\\<>"']{1,768})\)"""
)
_DNS_HOST = re.compile(
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}"
)


def telegram_markdown_blocks_html(text: str) -> str | None:
    """Return one HTML fragment, or None so callers can send plain chunks.

    Handles headings, flat bullet/ordered lists, quotes and fenced code.
    Only explicit HTTPS links are rendered inline. Other syntax and raw HTML
    remain literal; fenced and inline code are never inspected for links.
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
        content = "\n".join(map(_render_inline, quote))
        output.append(
            f"<blockquote>{content}</blockquote>"
            if content.strip()
            else "\n".join("&gt;" for _ in quote)
        )
        quote.clear()


def _render_line(line: str) -> str:
    heading = _HEADING.fullmatch(line)
    if heading and heading[1].strip():
        return "<b>" + _render_inline(heading[1]) + "</b>"
    bullet = _BULLET.fullmatch(line)
    if bullet and bullet[1].strip():
        return "• " + _render_inline(bullet[1])
    return _render_inline(line)


def _web_anchor(url: str) -> bool:
    if not url.isascii() or not url.isprintable():
        return False
    try:
        target = urlsplit(url)
        host = target.hostname or ""
    except ValueError:
        return False
    return (
        target.scheme == "https"
        and _DNS_HOST.fullmatch(host) is not None
        # Accept only a bare DNS host or its explicit default HTTPS port.
        and target.netloc.lower() in (host, f"{host}:443")
    )


def _render_inline(text: str) -> str:
    # Keep mixed inline code/raw HTML lines literal rather than reimplementing
    # CommonMark's nesting, backslash escapes, and code-span rules.
    if any(marker in text for marker in ("`", "<", ">")):
        return escape(text, quote=False)
    output: list[str] = []
    start = 0
    for match in _INLINE_LINK.finditer(text):
        label, url = match.groups()
        if not label.strip() or not _web_anchor(url):
            continue
        output.append(escape(text[start : match.start()], quote=False))
        output.append(f'<a href="{escape(url)}">{escape(label, quote=False)}</a>')
        start = match.end()
    output.append(escape(text[start:], quote=False))
    return "".join(output)
