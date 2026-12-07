"""The shared UTF-8 Fanqie chapter export format."""


def book_header(title: str, author: str) -> bytes:
    return f"书名：{title}\n作者：{author or '未知作者'}\n\n".encode()


def chapter_block(index: int, title: str, content: str) -> bytes:
    return f"第{index}章 {title}\n\n{content}\n".encode()
