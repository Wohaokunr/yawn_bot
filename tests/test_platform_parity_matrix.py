"""Check the parity matrix against the tool definitions used by the QQ agent."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest
from test_telegram_group_transport import core as core  # noqa: PLC0414 - pytest fixture

_REPO = Path(__file__).resolve().parents[1]
_MATRIX = _REPO / "docs/platform-parity.md"
_MILESTONES = _REPO / "docs/platform-parity-milestones.md"
_TOOL = re.compile(r"`([a-z][a-z0-9_]*)`")
_LINK = re.compile(r"\]\((\.\./[^)#]+)(?:#[^)]*)?\)")
_MIN_TABLE_LINES = 3  # Header, separator, and at least one data row.
_TABLE_SEPARATOR = re.compile(r":?-{3,}:?")
_TABLE_PIPE = re.compile(r"(?<!\\)\|")
_TEST_PATH = re.compile(
    r"(?:\.\./tests/test_[^/]+\.py|"
    r"\.\./webui/src/(?:[^/]+/)*[^/]+\.test\.tsx?)"
)
_DIFFERENCE = "已接受差异（拍板 2026-12-05）"


def _section(source: str, header: str) -> str:
    return next(part for part in source.split("\n## ") if part.startswith(header))


def _rows(section: str, columns: int) -> list[list[str]]:
    table: list[list[str]] = []
    for line in section.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        parts = _TABLE_PIPE.split(line.strip())
        assert parts[0] == parts[-1] == "", f"表格缺少左右边界：{line}"
        cells = [cell.strip() for cell in parts[1:-1]]
        assert len(cells) == columns and all(cells), f"表格列数或内容无效：{line}"
        table.append(cells)
    assert len(table) >= _MIN_TABLE_LINES, "表格缺少表头、分隔线或验收记录"
    assert all(_TABLE_SEPARATOR.fullmatch(cell) for cell in table[1]), "表格分隔线无效"
    rows = table[2:]
    names = [row[0] for row in rows]
    assert len(names) == len(set(names)), "矩阵功能行重复"
    return rows


@pytest.mark.parametrize(
    "line",
    ["| 漏列 | 🟡 |", "| 多列 | 🟡 | 证据 | 额外 |", "| 空证据 | 🟡 | |"],
)
def test_matrix_parser_rejects_malformed_rows_instead_of_skipping(line: str) -> None:
    table = f"| 功能 | 状态 | 证据 |\n|---|---|---|\n{line}\n"
    with pytest.raises(AssertionError, match="表格列数或内容无效"):
        _rows(table, 3)


def test_matrix_parser_allows_escaped_pipes_in_evidence() -> None:
    table = "| 功能 | 状态 | 证据 |\n|---|---|---|\n| 范例 | 🟡 | A \\| B |"
    assert _rows(table, 3) == [["范例", "🟡", r"A \| B"]]


@pytest.mark.usefixtures("core")
def test_matrix_lists_every_registered_qq_tool_once() -> None:
    from src.plugins.yawn_core.yawn_agent.private.tool_catalog import (
        FAMILY_OF,
        META_TOOLS,
    )
    from src.plugins.yawn_core.yawn_agent.tools.registry import (
        NATIVE_PROPOSAL_TOOL_NAMES,
        TOOL_DEFINITIONS,
    )

    source = _MATRIX.read_text(encoding="utf-8")
    private = _rows(_section(source, "私聊 Agent："), 3)
    group = _rows(_section(source, "群 Agent："), 3)
    for rows, registered in (
        (private, set(FAMILY_OF) | META_TOOLS),
        # Registry lookup also contains Telegram-only confirmation adapters.
        (group, {tool.name for tool in TOOL_DEFINITIONS}),
    ):
        names = Counter(name for row in rows for name in _TOOL.findall(row[1]))
        assert names == Counter(registered)
        assert all("[" in row[2] and "]" in row[2] for row in rows)
    assert not NATIVE_PROPOSAL_TOOL_NAMES & {
        name for row in group for name in _TOOL.findall(row[1])
    }


def test_matrix_accepted_differences_apply_only_to_telegram_and_have_evidence() -> None:
    source = _MATRIX.read_text(encoding="utf-8")
    first_paragraph = source.split("\n\n", maxsplit=2)[1]
    assert first_paragraph.startswith("**QQ 功能不缩减。**")
    public_rows = _rows(_section(source, "用户能做什么").split("### 已接受差异")[0], 4)
    difference_rows = _rows(
        _section(source, "用户能做什么").split("### 已接受差异")[1], 4
    )
    for _, qq, tg, evidence in [*public_rows, *difference_rows]:
        assert not any(value in qq for value in ("降级", "削减", _DIFFERENCE))
        assert "[" in evidence and "]" in evidence
        assert tg
    assert {row[0] for row in difference_rows} == {
        "@全体成员",
        "群头衔",
        "精华消息",
        "群荣誉",
        "合并转发",
        "戳一戳",
        "群文件",
        "群主动发言",
    }
    assert all(_DIFFERENCE in row[2] for row in difference_rows)
    for relative in _LINK.findall(source):
        assert (_MATRIX.parent / relative).is_file(), relative



def test_required_telegram_policy_is_explicit_in_the_matrix() -> None:
    source = _MATRIX.read_text(encoding="utf-8")
    public = _rows(_section(source, "用户能做什么").split("### 已接受差异")[0], 4)
    policy = {label: tg for label, _, tg, _ in public}
    required = {
        "群画像、群 Agent 入场": ("关闭 Bot 隐私模式", "群管理员"),
        "附件大小": ("⛔", "20 MiB", "10 MiB", "50 MiB"),
        "表情包": ("图片/动图", "真实 Telegram 贴纸包", "本期不做"),
        "好友闸门": ("/start",),
        "管理网页与我的空间": ("一次性码",),
        "连接和凭据": ("Token 不回显", "重启"),
        "大语音（官方上限内）": ("✅", "原生语音消息", "不改发文件"),
        "游戏、回放、身份链接": ("⏸", "狼人杀", "RPG", "不纳入"),
    }
    for label, terms in required.items():
        assert label in policy, label
        assert all(term in policy[label] for term in terms), label


def test_verified_matrix_rows_point_to_executable_tests() -> None:
    source = _MATRIX.read_text(encoding="utf-8")
    public = _rows(_section(source, "用户能做什么").split("### 已接受差异")[0], 4)
    private = _rows(_section(source, "私聊 Agent："), 3)
    group = _rows(_section(source, "群 Agent："), 3)
    for label, _, state, *details in [*public, *private, *group]:
        evidence = " ".join((state, *details))
        assert state.startswith(("✅", "🟡", "❌", "⛔", "⏸", _DIFFERENCE)), label
        has_test = any(
            _TEST_PATH.fullmatch(path) and (_MATRIX.parent / path).is_file()
            for path in _LINK.findall(evidence)
        )
        tracked = any(ref in evidence for ref in ("[group]", "[bridge]", "[parity]"))
        if state.startswith(("✅", "🟡", "⛔")):
            # A tracking issue documents a gap, but cannot prove the supported slice.
            assert has_test, label
        elif state.startswith("❌"):
            assert tracked, label
        elif state.startswith("⏸"):
            assert "[roadmap]" in evidence, label


def test_completion_checklist_has_no_wholly_unimplemented_row() -> None:
    source = _MATRIX.read_text(encoding="utf-8")
    public = _rows(_section(source, "用户能做什么").split("### 已接受差异")[0], 4)
    private = _rows(_section(source, "私聊 Agent："), 3)
    group = _rows(_section(source, "群 Agent："), 3)
    missing = [
        label for label, _, state, *_ in [*public, *private, *group]
        if state.startswith("❌")
    ]
    assert not missing, f"#197 仍有整行未接入：{', '.join(missing)}"


def test_milestone_records_have_test_links_and_keep_final_parity_open() -> None:
    record = _MILESTONES.read_text(encoding="utf-8")
    rows = _rows(record.split("\n## ", maxsplit=1)[0], 3)
    assert {row[0].split()[0] for row in rows} == {
        "M4",
        "M5",
        "M6",
        "M7",
        "M8",
        "M9",
        "M10",
    }
    for label, _, evidence in rows:
        paths = [
            path for path in _LINK.findall(evidence) if path.startswith("../tests/")
        ]
        assert paths, label
        assert all((_MILESTONES.parent / path).is_file() for path in paths), label
    assert any("M10" in row[0] and "开放" in row[0] for row in rows)
