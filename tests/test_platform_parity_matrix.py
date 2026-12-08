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
_DIFFERENCE = "已接受差异（拍板 2026-12-05）"


def _section(source: str, header: str) -> str:
    return next(part for part in source.split("\n## ") if part.startswith(header))


def _rows(section: str, columns: int) -> list[list[str]]:
    return [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in section.splitlines()
        if line.startswith("| ") and len(line.strip("|").split("|")) == columns
    ][1:]


@pytest.mark.usefixtures("core")
def test_matrix_lists_every_registered_qq_tool_once() -> None:
    from src.plugins.yawn_core.yawn_agent.private_tool_catalog import (
        FAMILY_OF,
        META_TOOLS,
    )
    from src.plugins.yawn_core.yawn_agent.tool_registry import TOOL_BY_NAME

    source = _MATRIX.read_text(encoding="utf-8")
    private = _rows(_section(source, "私聊 Agent："), 3)
    group = _rows(_section(source, "群 Agent："), 3)
    for rows, registered in (
        (private, set(FAMILY_OF) | META_TOOLS),
        (group, set(TOOL_BY_NAME)),
    ):
        names = Counter(name for row in rows for name in _TOOL.findall(row[1]))
        assert names == Counter(registered)
        assert all("[" in row[2] and "]" in row[2] for row in rows)


def test_matrix_accepted_differences_apply_only_to_telegram_and_have_evidence() -> None:
    source = _MATRIX.read_text(encoding="utf-8")
    assert "**QQ 功能不缩减。**" in source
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


def test_verified_matrix_rows_point_to_executable_tests() -> None:
    source = _MATRIX.read_text(encoding="utf-8")
    public = _rows(_section(source, "用户能做什么").split("### 已接受差异")[0], 4)
    private = _rows(_section(source, "私聊 Agent："), 3)
    group = _rows(_section(source, "群 Agent："), 3)
    for label, _, state, *details in [*public, *private, *group]:
        evidence = " ".join((state, *details))
        assert state.startswith(("✅", "🟡", "❌", "⛔", "⏸", _DIFFERENCE)), label
        has_test = any(
            path.startswith(("../tests/test_", "../webui/src/"))
            and path.endswith((".py", ".test.ts", ".test.tsx"))
            for path in _LINK.findall(evidence)
        )
        tracked = any(ref in evidence for ref in ("[group]", "[bridge]", "[parity]"))
        if state.startswith(("✅", "🟡", "⛔")):
            # A tracking issue documents a gap, but cannot prove the supported slice.
            assert has_test, label
        elif state.startswith("❌"):
            assert tracked, label


def test_milestone_records_have_test_links_and_keep_final_parity_open() -> None:
    record = _MILESTONES.read_text(encoding="utf-8")
    rows = _rows(record, 3)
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
