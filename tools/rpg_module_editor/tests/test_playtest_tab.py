"""试玩页 TUI 回归：草稿/磁盘数据源、异步结果和响应式布局。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from textual.widgets import Select, TabbedContent

from tools.rpg_module_editor.tests.harness import (
    RunningEditor,
    limit_saved_source_refresh,
)

if TYPE_CHECKING:
    from tools.rpg_module_editor.tabs.playtest_tab import PlaytestTab

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def _finish_run(editor: RunningEditor, tab: PlaytestTab) -> None:
    await editor.settle()
    worker = tab._worker
    assert worker is not None
    await worker.wait()
    await editor.settle()


async def test_playtest_tab_mounts_and_lists_endings(editor: RunningEditor) -> None:
    app = editor.app
    tab = app._playtest_tab
    assert tab.is_mounted
    assert tab._source.value == "draft"
    assert tab._ending.value == "truth_revealed"
    await editor.pilot.press("f6")
    await editor.settle()
    assert app.query_one(TabbedContent).active == "tab-playtest"


async def test_playtest_draft_runs_and_copies_json(editor: RunningEditor) -> None:
    app = editor.app
    tab = app._playtest_tab
    tab._seed.value = "0"
    tab._ending.value = "truth_revealed"
    tab._max_depth.value = "32"
    tab._max_states.value = "50000"
    tab._run_button.press()
    await _finish_run(editor, tab)
    assert tab._result is not None and tab._result.ok
    assert tab._result.final_ending is not None
    assert tab._result.final_ending["id"] == "truth_revealed"
    tab._copy_button.press()
    await editor.settle()
    assert json.loads(app.clipboard) == tab._result.to_dict()


async def test_playtest_saved_source_ignores_invalid_unsaved_draft(
    editor: RunningEditor, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = editor.app
    tab = app._playtest_tab
    app.draft.data["id"] = "INVALID ID"
    app.on_data_changed()
    await editor.settle()
    limit_saved_source_refresh(monkeypatch)
    tab._source.value = "saved"
    await editor.settle()
    assert tab._ending.value == "truth_revealed"
    tab._seed.value = "0"
    tab._max_depth.value = "32"
    tab._max_states.value = "50000"
    tab._run_button.press()
    await _finish_run(editor, tab)
    assert tab._result is not None and tab._result.ok
    assert tab._result.module_id == "yuzhai_old_house"


async def test_playtest_reports_invalid_target_and_zero_search(
    editor: RunningEditor,
) -> None:
    await editor.resize(100, 36)
    tab = editor.app._playtest_tab
    tab._ending.set_options([("不存在", "missing_ending")])
    tab._ending.value = "missing_ending"
    tab._run_button.press()
    await _finish_run(editor, tab)
    assert tab._result is not None
    assert tab._result.reason == "unknown_ending"
    assert tab._result.explored_states == 0


@pytest.mark.parametrize("size", [(80, 32), (100, 36), (140, 44)])
async def test_playtest_tab_is_responsive(
    editor: RunningEditor, size: tuple[int, int]
) -> None:
    app = editor.app
    await editor.resize(*size)
    app.query_one(TabbedContent).active = "tab-playtest"
    await editor.settle()
    tab = app._playtest_tab
    assert tab.region.width > 0
    assert tab._trace.region.height > 0
    assert isinstance(tab._source, Select)


async def test_playtest_controls_remain_visible_on_wide_screen(
    editor: RunningEditor,
) -> None:
    """Settings rows must not consume all available height via a 1fr default."""
    app = editor.app
    await editor.resize(179, 47)
    app.query_one(TabbedContent).active = "tab-playtest"
    await editor.settle()
    tab = app._playtest_tab
    assert tab._run_button.region.height > 0
    assert tab._copy_button.region.height > 0
    assert tab.query_one("#playtest-output").region.height > 0
    assert tab._run_button.region.bottom < app.size.height
