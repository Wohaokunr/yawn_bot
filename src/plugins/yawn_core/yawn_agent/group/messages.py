# ruff: noqa: E501, C901
"""各平台群消息共用的标准表示、提示词投影和持久化脱敏。"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

MAX_MEDIA_REFS = 20
MAX_REPLY_ENTRY_CHARS = 240
MAX_REPLY_TOTAL_CHARS = 720
MAX_REPLY_NICKNAME_CHARS = 24
MAX_FORWARD_PROMPT_NODES = 12
MAX_FORWARD_PROMPT_CHARS = 1800
_KIB = 1024


@dataclass(slots=True)
class SegmentNode:
    type: str
    data: dict[str, Any] = field(default_factory=dict)
    text: str = ""
    children: list["SegmentNode"] = field(default_factory=list)
    depth: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ForwardNode:
    user_id: int | None = None
    nickname: str = "未知用户"
    content: str = ""
    segments: list[SegmentNode] = field(default_factory=list)
    media_refs: list[dict[str, Any]] = field(default_factory=list)
    children: list["ForwardNode"] = field(default_factory=list)
    depth: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class NormalizedMessage:
    plain_text: str
    segments: list[SegmentNode]
    media_refs: list[dict[str, Any]] = field(default_factory=list)
    reply_chain: list[dict[str, Any]] = field(default_factory=list)
    forward_tree: list[ForwardNode] = field(default_factory=list)
    mentions: list[int] = field(default_factory=list)
    truncated: bool = False
    # 仅用于本进程内执行追踪；不进入 as_dict/storage_dict，因此不会形成
    # 第二份长期消息副本。
    parse_trace: list[dict[str, Any]] = field(default_factory=list)
    # Process-only trigger metadata. It is intentionally excluded from as_dict/storage_dict.
    trigger_source: str | None = None
    trigger_signals: dict[str, bool] = field(default_factory=dict)
    # 入口合批时被吸收进本轮的其他群消息 id（不含本条）；同样只在进程内使用。
    merged_message_ids: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "plain_text": self.plain_text,
            "segments": [item.as_dict() for item in self.segments],
            "media_refs": self.media_refs,
            "reply_chain": self.reply_chain,
            "forward_tree": [item.as_dict() for item in self.forward_tree],
            "mentions": self.mentions,
            "truncated": self.truncated,
        }

    def intent_text(self) -> str:
        """Return only user-authored text segments for deterministic routing.

        ``plain_text`` intentionally contains placeholders such as ``[图片]``
        and ``@123`` for model context. Those placeholders describe the input
        message and must not be mistaken for a request to send an image or @ a
        member when choosing outbound tool schemas.
        """

        return "".join(
            str(item.data.get("text") or item.text or "")
            for item in self.segments
            if item.type == "text"
        ).strip()

    def semantic_query_text(self) -> str:
        """Return the semantic query for dialogue/context selection.

        A trigger-only @ is an interaction signal, not an opaque non-text payload.
        Keep real media/reply/forward messages on the normal prompt path so images,
        files and quoted content are never mislabeled as an empty mention.
        """

        has_payload = bool(
            self.intent_text()
            or self.media_refs
            or self.reply_chain
            or self.forward_tree
        )
        mention_only = bool(self.trigger_signals.get("mention")) and not has_payload
        if mention_only:
            return "[用户仅@机器人，没有附加正文]"
        return self.prompt_text()

    def prompt_text(self) -> str:
        """生成不会把二进制或完整 API payload 带入提示词的文本。"""

        parts: list[str] = []
        if self.reply_chain:
            # 引用链存储顺序为直接引用→最深层；提示词按时间顺序渲染
            # （最深层在前），让模型先读到被引用的上下文再读当前正文。
            quoted: list[str] = []
            used = 0
            for entry in reversed(self.reply_chain):
                nickname = str(entry.get("nickname") or "未知用户")[
                    :MAX_REPLY_NICKNAME_CHARS
                ]
                text = str(entry.get("text") or "").strip() or "[非文本消息]"
                if len(text) > MAX_REPLY_ENTRY_CHARS:
                    text = text[:MAX_REPLY_ENTRY_CHARS] + "…"
                line = f"[引用消息 {nickname}: {text}]"
                if used + len(line) > MAX_REPLY_TOTAL_CHARS:
                    quoted.append("[更早的引用已省略]")
                    break
                used += len(line)
                quoted.append(line)
            parts.extend(quoted)
        if self.plain_text:
            parts.append(self.plain_text)
        if self.media_refs:
            labels = ", ".join(
                f"{index}:{_media_prompt_label(item)}"
                for index, item in enumerate(self.media_refs, start=1)
            )
            parts.append(f"[媒体: {labels}]")
        if self.forward_tree:
            lines: list[str] = []
            used = 0

            def visit(nodes: list[ForwardNode]) -> None:
                nonlocal used
                for node in nodes:
                    if len(lines) >= MAX_FORWARD_PROMPT_NODES or used >= MAX_FORWARD_PROMPT_CHARS:
                        return
                    nickname = str(node.nickname or "未知用户")[:MAX_REPLY_NICKNAME_CHARS]
                    content = " ".join(str(node.content or "").split())[:360]
                    if not content:
                        content = "[非文本消息]"
                    line = f"{nickname}: {content}"
                    remaining = MAX_FORWARD_PROMPT_CHARS - used
                    if len(line) > remaining:
                        line = line[:remaining]
                    if line:
                        lines.append(line)
                        used += len(line)
                    visit(node.children)

            visit(self.forward_tree)
            if lines:
                suffix = "\n[更多转发节点已省略]" if len(lines) >= MAX_FORWARD_PROMPT_NODES else ""
                parts.append("[转发摘要]\n" + "\n".join(lines) + suffix)
            else:
                parts.append("[包含转发消息]")
        return " ".join(parts) or "[非文本消息]"

    def storage_dict(self) -> dict[str, Any]:
        """Return a redacted form safe for long-lived database storage."""

        def _is_local_file_ref(text: str) -> bool:
            # 含 Windows 盘符路径（C:\...），本机运行平台就是 win32。
            return text.startswith(("http://", "https://", "/", "\\")) or bool(
                re.match(r"^[A-Za-z]:[\\/]", text)
            )

        def redact(value: Any) -> Any:
            if isinstance(value, dict):
                output: dict[str, Any] = {}
                for key, item in value.items():
                    if key in {"url", "path"}:
                        continue
                    if key == "file":
                        # Keep a short opaque identifier, never a local path or
                        # signed remote URL.
                        text = str(item)
                        output[key] = (
                            "[redacted]" if _is_local_file_ref(text) else text[-96:]
                        )
                        continue
                    output[key] = redact(item)
                return output
            if isinstance(value, list):
                return [redact(item) for item in value]
            return value

        stored = redact(self.as_dict())

        def scrub_segments(value: Any) -> None:
            if isinstance(value, dict):
                segment_type = str(value.get("type") or "").strip().lower()
                if segment_type in {"json", "xml"} and "data" in value:
                    # 卡片正文可能包含任意 URL/富文本/嵌套 payload；长期存储只保留
                    # “收到过这种段”的事实，不保留原始卡片内容。
                    value["data"] = {}
                    value["text"] = "[JSON卡片]" if segment_type == "json" else "[XML卡片]"
                for item in value.values():
                    scrub_segments(item)
            elif isinstance(value, list):
                for item in value:
                    scrub_segments(item)

        scrub_segments(stored)
        return stored


def _safe_media_size(value: object) -> str | None:
    try:
        size = int(str(value)) if value is not None else 0
    except (TypeError, ValueError):
        return None
    if size <= 0:
        return None
    if size < _KIB:
        return f"{size} B"
    if size < _KIB * _KIB:
        return f"{size / _KIB:.1f} KiB"
    return f"{size / (_KIB * _KIB):.1f} MiB"


def _media_prompt_label(ref: dict[str, Any]) -> str:
    media_type = str(ref.get("type") or "media")
    source = str(ref.get("source") or "current")
    source_label = {"current": "当前", "reply": "引用", "forward": "转发"}.get(
        source, "相关"
    )
    if media_type == "file":
        name = str(ref.get("name") or "文件")[:80]
        size = _safe_media_size(ref.get("size"))
        return f"{source_label}文件 {name}{f' {size}' if size else ''}"
    if media_type == "image" and ref.get("sticker"):
        return f"{source_label}表情包"
    return f"{source_label}{ {'image': '图片', 'record': '语音', 'video': '视频'}.get(media_type, media_type) }"


OPTED_OUT_REPLY_NICKNAME = "已退出成员"
OPTED_OUT_REPLY_TEXT = "[该成员已退出 Agent 记忆，引用内容已隐藏]"


def _as_user_id(value: Any) -> int | None:
    try:
        user_id = int(str(value))
    except (TypeError, ValueError):
        return None
    return user_id or None


def redact_opted_out_reply_chain(
    chain: list[dict[str, Any]],
    opted_out: set[int] | frozenset[int],
) -> tuple[list[dict[str, Any]], bool]:
    """把退出 Agent 记忆成员的引用条目替换为不可识别的占位符。

    只保留 ``message_id``（用于引用结构/回复校验），去掉作者、昵称、正文和
    媒体类型，避免被引用成员的内容经引用链进入 Prompt 或长期存储。
    """

    if not opted_out or not chain:
        return chain, False
    changed = False
    output: list[dict[str, Any]] = []
    for entry in chain:
        if isinstance(entry, dict) and _as_user_id(entry.get("user_id")) in opted_out:
            output.append(
                {
                    "message_id": entry.get("message_id"),
                    "user_id": None,
                    "nickname": OPTED_OUT_REPLY_NICKNAME,
                    "text": OPTED_OUT_REPLY_TEXT,
                    "media_types": [],
                }
            )
            changed = True
        else:
            output.append(entry)
    return output, changed


def redact_opted_out_media_refs(
    refs: list[dict[str, Any]],
    opted_out: set[int] | frozenset[int],
) -> tuple[list[dict[str, Any]], bool]:
    """丢弃来自退出成员（引用/转发来源）的媒体引用。"""

    if not opted_out or not refs:
        return refs, False
    kept = [
        item
        for item in refs
        if not (
            isinstance(item, dict)
            and _as_user_id(item.get("source_user_id")) in opted_out
        )
    ]
    return kept, len(kept) != len(refs)


def redact_opted_out_replies(
    normalized: NormalizedMessage,
    opted_out: set[int] | frozenset[int],
) -> bool:
    """就地清除当前消息引用链/媒体中属于退出成员的内容，返回是否有改动。"""

    chain, chain_changed = redact_opted_out_reply_chain(
        normalized.reply_chain, opted_out
    )
    refs, refs_changed = redact_opted_out_media_refs(normalized.media_refs, opted_out)
    normalized.reply_chain = chain
    normalized.media_refs = refs
    return chain_changed or refs_changed
