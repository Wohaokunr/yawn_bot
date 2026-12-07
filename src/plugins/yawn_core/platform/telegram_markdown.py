"""Render a conservative Markdown block subset into Telegram-safe HTML."""

from __future__ import annotations

import re
from html import escape
from urllib.parse import urlsplit

from .capabilities import platform_capabilities
from .identity import Platform

_FIRST_PRINTABLE_ASCII = 0x20
_MAX_RICH_INPUT_MULTIPLIER = 16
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
    if limit is None or not _fits_markdown_input(text, limit):
        return None
    blocks = _render_blocks(text)
    return None if blocks is None else "\n".join(blocks)


def telegram_markdown_html_chunks(text: str) -> tuple[str, ...] | None:
    """Prepare a whole reply; split only between complete formatted blocks.

    Count the entire encoded HTML conservatively on the multipart path, so
    escaping cannot push a chunk over the limit. An oversized code fence uses
    separately closed <pre> blocks without changing its contents. If a block
    still cannot fit, choose plain text before attempting any delivery.
    """
    single = telegram_markdown_blocks_html(text)
    if single is not None:
        return (single,)
    limit = platform_capabilities(Platform.TELEGRAM).max_text_utf16_units
    # Bound markup preparation separately from the existing plain fallback.
    if limit is None or not _fits_markdown_input(
        text, limit * _MAX_RICH_INPUT_MULTIPLIER
    ):
        return None
    blocks = _render_blocks(text, max_code_units=limit)
    return None if blocks is None else _pack_html_blocks(blocks, limit)


def _pack_html_blocks(blocks: list[str], limit: int) -> tuple[str, ...] | None:
    chunks: list[str] = []
    pending: list[str] = []
    size = 0
    for index, block in enumerate(blocks):
        part = block + ("\n" if index + 1 < len(blocks) else "")
        units = len(part.encode("utf-16-le")) // 2
        if units > limit:
            return None
        if size + units > limit:
            chunk = "".join(pending)
            if not chunk.strip():
                return None
            chunks.append(chunk)
            pending.clear()
            size = 0
        pending.append(part)
        size += units
    tail = "".join(pending)
    if not tail.strip():
        return None
    return (*chunks, tail)


def _fits_markdown_input(text: str, limit: int) -> bool:
    if len(text) > limit or not text.strip():
        return False
    try:
        units = len(text.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        return False
    return units <= limit and not any(
        ord(c) < _FIRST_PRINTABLE_ASCII and c not in "\r\n\t" for c in text
    )


def _code_blocks(text: str, limit: int | None) -> list[str]:
    if limit is None:
        return [f"<pre>{escape(text, quote=False)}</pre>"]
    # Keep the wrapper and a future between-block separator within the wire budget.
    budget = limit - len("<pre></pre>") - 1
    if budget <= 0:
        return []
    blocks: list[str] = []
    tokens: list[str] = []
    units = 0
    for char in text:
        token = escape(char, quote=False)
        size = len(token.encode("utf-16-le")) // 2
        if size > budget:
            return []
        if units + size > budget:
            chunk = "".join(tokens)
            if not chunk.strip():
                return []
            blocks.append(f"<pre>{chunk}</pre>")
            tokens.clear()
            units = 0
        tokens.append(token)
        units += size
    tail = "".join(tokens)
    if not tail.strip():
        return []
    blocks.append(f"<pre>{tail}</pre>")
    return blocks


def _render_blocks(text: str, *, max_code_units: int | None = None) -> list[str] | None:
    output: list[str] = []
    fence = ""
    code: list[str] = []
    quote: list[str] = []

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if fence:
            stripped = line.rstrip(" \t")
            if stripped.startswith(fence) and stripped.rstrip(fence[0]) == "":
                if not any(fragment.strip() for fragment in code):
                    return None
                blocks = _code_blocks("\n".join(code), max_code_units)
                if not blocks:
                    return None
                output.extend(blocks)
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
    return output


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
