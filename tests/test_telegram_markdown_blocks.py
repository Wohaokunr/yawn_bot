"""Detached Telegram block formatting; no Bot or network is involved."""

from typing import Any

import pytest
from test_platform_identity import platform

__all__ = ["platform"]

_LIMIT = 4096


@pytest.fixture
def render(platform: Any) -> Any:  # noqa: ARG001 - bootstrap
    from src.plugins.yawn_core.platform.telegram_markdown import (
        telegram_markdown_blocks_html,
    )

    return telegram_markdown_blocks_html


def test_simple_markdown_blocks_render_as_telegram_tags(render: Any) -> None:
    text = (
        "# 标题\n- <条目> & 文字\n2. 次序\n> 第一行\n> 第二行\n\n"
        "```py\nif x < y:\n    f()\n```"
    )
    assert render(text) == (
        "<b>标题</b>\n• &lt;条目&gt; &amp; 文字\n2. 次序\n"
        "<blockquote>第一行\n第二行</blockquote>\n\n<pre>if x &lt; y:\n    f()</pre>"
    )


def test_untrusted_inline_markup_is_always_literal(render: Any) -> None:
    text = '<a href="tg://user?id=42">text</a> [example](https://example.invalid) &lt;'
    assert render(text) == (
        '&lt;a href="tg://user?id=42"&gt;text&lt;/a&gt; '
        "[example](https://example.invalid) &amp;lt;"
    )


def test_code_fence_only_closes_on_matching_marker_and_length(render: Any) -> None:
    assert render("~~~~\n~~~\n## 不处理\n~&<>\n~~~~~") == (
        "<pre>~~~\n## 不处理\n~&amp;&lt;&gt;</pre>"
    )


@pytest.mark.parametrize(
    "text",
    [
        "    ",
        "```py\nunfinished",
        "```\n \n```",
        "text\x00",
        "text\ud800",
        "🌙" * (_LIMIT // 2 + 1),
    ],
)
def test_invalid_or_oversized_rich_text_falls_back_as_a_whole(
    render: Any, text: str
) -> None:
    assert render(text) is None


def test_utf16_boundary_preserves_one_valid_html_message(render: Any) -> None:
    text = "🦊" * (_LIMIT // 2)
    assert render(text) == text


def test_safe_explicit_https_links_in_blocks_are_escaped(render: Any) -> None:
    text = (
        "# [文档 & 帮助](https://docs.example.com/p?a=1&b=2)\n"
        "> [FAQ](https://example.org:443/faq#first)"
    )
    assert render(text) == (
        '<b><a href="https://docs.example.com/p?a=1&amp;b=2">文档 &amp; 帮助</a></b>\n'
        '<blockquote><a href="https://example.org:443/faq#first">FAQ</a></blockquote>'
    )


@pytest.mark.parametrize(
    "text",
    [
        "[text](tg://user?id=42)",
        "[text](http://example.com)",
        "[text](https://account@example.com)",
        "[text](https://example.com:8080)",
        "[text](https:///example.com)",
        "[text](https://example.com.e xample.net)",
        "![image](https://example.com/pic)",
        r"\[escaped](https://example.com)",
        "`[code](https://example.com)`",
        "```\n[code](https://example.com)\n```",
    ],
)
def test_unsupported_links_remain_unlinked(render: Any, text: str) -> None:
    html = render(text)
    assert html is not None and "<a " not in html


def test_long_fence_splits_into_independently_closed_messages(
    platform: Any,  # noqa: ARG001 - bootstrap
) -> None:
    import re
    from html import unescape

    from src.plugins.yawn_core.platform.telegram_markdown import (
        telegram_markdown_html_chunks,
    )

    code = "\n".join(f'print("<&🌙>")  # {line:04d}' for line in range(540))
    chunks = telegram_markdown_html_chunks(f"```py\n{code}\n```")
    assert chunks is not None and len(chunks) > 1
    assert all(len(chunk.encode("utf-16-le")) // 2 <= _LIMIT for chunk in chunks)
    decoded = []
    for chunk in chunks:
        pre = re.findall(r"<pre>(.*?)</pre>", chunk, flags=re.DOTALL)
        assert pre and all("<" not in item for item in pre)
        decoded.extend(map(unescape, pre))
    assert "".join(decoded) == code
