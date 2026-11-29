"""应用级冒烟测试：Textual 无头驱动整个编辑器。

核心不变式：编辑器对模组的判定与引擎 load_modules 口径一致——
校验页零 ERROR 的模组必须能通过 ModuleDef.model_validate。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
import yaml
from textual.widgets import Button, DirectoryTree, Footer, TabbedContent

from tools.rpg_module_editor.dialogs import ModuleDirectoryTree, OpenFileScreen
from tools.rpg_module_editor.schema_loader import ModuleDef
from tools.rpg_module_editor.tabs import move_item
from tools.rpg_module_editor.tabs.report_tab import collect_issues
from tools.rpg_module_editor.tests.harness import (
    YUZHAI,
    RunningEditor,
    wait_mounted,
    wait_until,
)
from tools.rpg_module_editor.widgets import ConfirmScreen

if TYPE_CHECKING:
    from pathlib import Path

_ALL_TABS = (
    "tab-module",
    "tab-scenes",
    "tab-npcs",
    "tab-monsters",
    "tab-clues",
    "tab-deductions",
    "tab-endings",
    "tab-events",
    "tab-yaml",
    "tab-report",
)

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_all_tabs_mount_and_zero_errors(editor: RunningEditor) -> None:
    """遍历全部 Tab 无异常；yuzhai 校验零 ERROR（与引擎口径一致）。"""
    app = editor.app
    tc = app.query_one(TabbedContent)
    for tab_id in _ALL_TABS:
        tc.active = tab_id
        await editor.settle()
    ModuleDef.model_validate(app.draft.data)
    issues, structure_ok = collect_issues(app.draft.data)
    errors = [i for i in issues if i.severity == "ERROR"]
    assert structure_ok and not errors, [(i.path_label, i.message) for i in errors]


async def test_edit_dirty_and_save_roundtrip(
    editor: RunningEditor, tmp_path: Path
) -> None:
    """编辑 → 脏标记 → 保存 → 引擎口径复核。"""
    app = editor.app
    assert not app.draft.dirty
    app._module_tab._description.input.value = "被冒烟测试修改的简介"
    await wait_until(
        editor.pilot,
        lambda: app.draft.data["description"] == "被冒烟测试修改的简介",
    )
    assert app.draft.dirty
    target = tmp_path / "roundtrip.yaml"
    app._write_to(target)
    await editor.settle()
    assert not app.draft.dirty
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert ModuleDef.model_validate(raw).description == "被冒烟测试修改的简介"


async def test_yaml_source_tab_apply(editor: RunningEditor) -> None:
    """YAML 源码页：文本编辑 → 应用 → 状态整体替换。"""
    app = editor.app
    tc = app.query_one(TabbedContent)
    tc.active = "tab-yaml"
    await editor.settle()
    text = app._yaml_tab.area.text
    assert "id: yuzhai_old_house" in text
    for scene_id in ("porch", "living_room", "study", "basement"):
        assert scene_id in text
    edited = text.replace(
        "description: 一封来信将你们引向雨夜的沈家旧宅。",
        "description: 源码页直改的简介。",
    )
    assert edited != text
    await wait_mounted(editor.pilot, app._yaml_tab.area)
    app._yaml_tab.area.text = edited
    await wait_until(editor.pilot, lambda: app._yaml_tab.area.text == edited)
    assert app._yaml_tab.apply_to_form()
    await wait_until(
        editor.pilot,
        lambda: str(app.draft.data["description"]).startswith("源码页直改的简介。"),
    )
    ModuleDef.model_validate(app.draft.data)


async def test_scene_edit_and_rename_cascade(editor: RunningEditor) -> None:
    """场景表单编辑写回；改名级联 start_scene 与出口引用。"""
    app = editor.app
    app.query_one(TabbedContent).active = "tab-scenes"
    await editor.settle()
    st = app._scenes_tab
    st._scene_idx = 1
    st._fill_scene_form()
    st._fill_check_list()
    await editor.settle()
    scene = st._current_scene()
    assert scene is not None and scene["id"] == "living_room"
    await wait_mounted(editor.pilot, st._check_form._success.area)
    st._check_form._success.area.text = "冒烟改写的成功文案"
    await wait_until(
        editor.pilot,
        lambda: scene["checks"][0]["success_text"] == "冒烟改写的成功文案",
    )
    prio = scene["checks"][0]["priority"]
    assert prio == 1 and isinstance(prio, int)
    data = app.draft.data
    study_idx = next(i for i, s in enumerate(data["scenes"]) if s.get("id") == "study")
    st._scene_idx = study_idx
    st._fill_scene_form()
    st._scene_id.input.value = "study_room"
    await wait_until(
        editor.pilot,
        lambda: (
            "study_room"
            in [e.get("to_scene") for s in data["scenes"] for e in s.get("exits", [])]
        ),
    )
    to_scenes = [e.get("to_scene") for s in data["scenes"] for e in s.get("exits", [])]
    assert "study_room" in to_scenes and "study" not in to_scenes
    ModuleDef.model_validate(data)


async def test_npc_schedule_and_secret_leak(editor: RunningEditor) -> None:
    """NPC 行程编辑写回；机密泄露实时检查。"""
    app = editor.app
    app.query_one(TabbedContent).active = "tab-npcs"
    await editor.settle()
    nt = app._npcs_tab
    nt._npc_idx = 0
    nt._fill_npc_form()
    nt._fill_schedule()
    await editor.settle()
    npc = nt._current_npc()
    assert npc is not None and npc["id"] == "butler"
    nt.query_one(TabbedContent).active = "tab-npc-schedule"
    await editor.settle()
    await wait_mounted(editor.pilot, nt._schedule_form._activity.input)
    nt._schedule_form._activity.input.value = "冒烟改写的活动"
    await wait_until(
        editor.pilot,
        lambda: npc["schedule"][0]["activity"] == "冒烟改写的活动",
    )
    secret = str(npc["secrets"][0])
    nt._write_npc_field("knows", [*npc.get("knows", []), secret])
    await editor.settle()
    assert "✗" in str(nt._leak_feedback.render())
    nt._write_npc_field("knows", [k for k in npc["knows"] if k != secret])
    await editor.settle()
    ModuleDef.model_validate(app.draft.data)


async def test_quit_guard_shows_confirm(editor: RunningEditor) -> None:
    """脏状态下 ctrl+q 弹确认框；取消后应用仍在。"""
    app = editor.app
    app._module_tab._description.input.value = "制造脏状态"
    await wait_until(editor.pilot, lambda: app.draft.dirty)
    await editor.pilot.press("ctrl+q")
    await editor.settle()
    assert isinstance(app.screen, ConfirmScreen)
    await editor.pilot.press("escape")
    await editor.settle()
    assert not isinstance(app.screen, ConfirmScreen)


async def test_new_module_skeleton_is_clean(editor: RunningEditor) -> None:
    """新建（骨架）初始即结构合法、无 ERROR。"""
    await editor.install_blank()
    app = editor.app
    ModuleDef.model_validate(app.draft.data)
    issues, ok = collect_issues(app.draft.data)
    assert ok
    assert not [i for i in issues if i.severity == "ERROR"]
    assert app.draft.path is None


async def test_module_file_tree_only_exposes_yaml(
    editor: RunningEditor, tmp_path: Path
) -> None:
    """文件选择器过滤非 YAML 文件，但保留目录供继续浏览。"""
    await editor.resize(100, 36)
    (tmp_path / "nested").mkdir()
    paths = [
        tmp_path / "module.yaml",
        tmp_path / "module.yml",
        tmp_path / "notes.txt",
        tmp_path / "data.sqlite3",
        tmp_path / "nested",
    ]
    app = editor.app
    app.push_screen(OpenFileScreen(tmp_path))
    await editor.settle()
    tree = app.screen.query_one(ModuleDirectoryTree)
    assert list(tree.filter_paths(paths)) == [
        tmp_path / "module.yaml",
        tmp_path / "module.yml",
        tmp_path / "nested",
    ]


async def test_open_toolbar_and_file_picker(
    editor: RunningEditor, tmp_path: Path
) -> None:
    """工具栏 / Ctrl+O 可打开文件面板，并能确认选中文件。"""
    await editor.resize(120, 40)
    target = tmp_path / "opened.yaml"
    target.write_text(YUZHAI.read_text(encoding="utf-8"), encoding="utf-8")
    app = editor.app
    assert app.query_one(Footer)
    assert app.query_one("#toolbar-open", Button)
    await editor.pilot.press("ctrl+tab")
    await editor.settle()
    assert app.query_one(TabbedContent).active == "tab-scenes"
    await editor.pilot.press("ctrl+shift+tab")
    await editor.settle()
    assert app.query_one(TabbedContent).active == "tab-module"

    await editor.pilot.press("ctrl+o")
    await editor.settle()
    assert isinstance(app.screen, OpenFileScreen)
    screen = cast("OpenFileScreen", app.screen)
    assert screen.query_one(DirectoryTree)
    screen._set_selected(target)
    screen.query_one(".-open", Button).press()
    await editor.settle()
    assert app.draft.path == target
    assert not app.draft.dirty


@pytest.mark.parametrize("terminal_width", [70, 100, 140])
async def test_schedule_coverage_adapts_to_terminal_width(
    editor: RunningEditor, terminal_width: int
) -> None:
    """时间条随可用宽度聚合，刻度和覆盖条都不得换行。"""
    app = editor.app
    await editor.resize(terminal_width, 36)
    app.query_one(TabbedContent).active = "tab-npcs"
    await editor.settle()
    app._npcs_tab.query_one(TabbedContent).active = "tab-npc-schedule"
    await editor.settle()
    coverage = app._npcs_tab._coverage
    rendered = cast("Any", coverage.render()).plain.splitlines()
    assert len(rendered[0]) == coverage._timeline_width()
    assert len(rendered[1]) == coverage._timeline_width()
    assert rendered[0].strip().startswith("0")
    assert rendered[0].strip().endswith("24")


async def test_schedule_edit_and_move_preserve_selection(
    editor: RunningEditor,
) -> None:
    """行程编辑和排序后继续选中原条目；边界移动不改变数据或索引。"""
    app = editor.app
    await editor.resize(100, 40)
    app.query_one(TabbedContent).active = "tab-npcs"
    await editor.settle()
    nt = app._npcs_tab
    nt._entry_idx = 1
    nt._fill_entry_form()
    nt._write_schedule_field("from", "23:15")
    assert nt._entry_idx == 1
    assert nt._schedule_list.highlighted == 1

    entries = nt._current_npc()["schedule"]  # type: ignore[index]
    selected = entries[1]
    new_idx = move_item(entries, nt._entry_idx, 1)
    target_idx = 2
    assert new_idx == target_idx and entries[target_idx] is selected
    nt._fill_schedule(new_idx)
    assert nt._entry_idx == target_idx
    before = list(entries)
    assert move_item(entries, nt._entry_idx, 1) is None
    assert entries == before


async def test_schedule_coverage_time_edge_cases(editor: RunningEditor) -> None:
    """全天、跨午夜、条件、非法时间与空行程均可稳定渲染。"""
    await editor.resize(80, 32)
    coverage = editor.app._npcs_tab._coverage
    cases = [
        [{"from": "00:00", "to": "00:00", "away": True}],
        [{"from": "23:00", "to": "02:00", "scene": "entrance"}],
        [{"from": "10:00", "to": "11:00", "condition": "flag:x"}],
        [{"from": "bad", "to": "11:00", "away": True}],
        [],
    ]
    for schedule in cases:
        coverage.refresh_coverage(schedule)
        lines = cast("Any", coverage.render()).plain.splitlines()
        assert len(lines[0]) == coverage._timeline_width()
        assert len(lines[1]) == coverage._timeline_width()
