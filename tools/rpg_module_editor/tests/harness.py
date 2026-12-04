"""共享的 Textual 编辑器夹具。

每个测试模块只启动一次 ``ModuleEditorApp``。单独 ``run_test()`` 会为约九百个
控件重算样式，重复启动是 UI 套件的主要耗时。用例之间恢复同一份雨夜旧宅草稿。
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

from textual.widgets import Select, TabbedContent

from tools.rpg_module_editor.schema_loader import modules_dir
from tools.rpg_module_editor.state import ModuleDraft
from tools.rpg_module_editor.tabs.playtest_tab import PlaytestTab

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest
    from textual.pilot import Pilot
    from textual.widget import Widget

    from tools.rpg_module_editor.app import ModuleEditorApp

YUZHAI = modules_dir() / "yuzhai_old_house.yaml"
DEFAULT_SIZE = (140, 44)
_SAVED_SOURCE = "saved"
_DRAFT_SOURCE = "draft"


class RunningEditor:
    """一个已经挂载的编辑器，以及把它恢复到雨夜旧宅初始状态的方法。"""

    def __init__(self, app: ModuleEditorApp, pilot: Pilot[None]) -> None:
        self.app = app
        self.pilot = pilot
        self._data = copy.deepcopy(app.draft.data)
        self._path = app.draft.path
        self._header = app.draft.header

    async def settle(self, rounds: int = 1) -> None:
        # pause(0) 只等「已经入队」的消息。输入框和引用列表会在下一拍再投递
        # Changed / FieldChanged，多等一轮才能看到写回。
        for _ in range(rounds):
            await self.pilot.pause(0)
            await self.pilot.pause(0)

    async def resize(self, width: int, height: int) -> None:
        if (self.app.size.width, self.app.size.height) != (width, height):
            await self.pilot.resize_terminal(width, height)
        await self.settle()

    async def reset(self) -> None:
        app = self.app
        while len(app.screen_stack) > 1:
            app.pop_screen()
        tab = app._playtest_tab
        # 数据源停在「已保存」时，refresh_tab 里的 set_options 会把选择打回草稿，
        # 从而再次进入 on_select_changed，形成数千次磁盘重载。复位前先收回草稿源。
        if tab.is_mounted and tab._source_value() != _DRAFT_SOURCE:
            with tab._source.prevent(Select.Changed):
                tab._source.value = _DRAFT_SOURCE
        worker = tab._worker
        if worker is not None and not worker.is_finished:
            worker.cancel()
        app._install_draft(
            ModuleDraft(
                copy.deepcopy(self._data),
                path=self._path,
                header=self._header,
            )
        )
        app.query_one(TabbedContent).active = "tab-module"
        if tab.is_mounted:
            tab._result = None
        await self.resize(*DEFAULT_SIZE)

    async def install_blank(self) -> None:
        self.app._install_draft(ModuleDraft())
        await self.settle()


async def wait_until(
    pilot: Pilot[None],
    predicate: Callable[[], bool],
    *,
    attempts: int = 40,
) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await pilot.pause(0)
    raise AssertionError("异步更新未完成")


async def wait_mounted(pilot: Pilot[None], widget: Widget) -> None:
    await wait_until(pilot, lambda: widget.is_mounted)


def limit_saved_source_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """磁盘源的 Select 回写会让 ``refresh_tab`` 再次 ``set_options`` 并重入。

    第一次刷新已经从磁盘读取结局并写回控件；后续重入只重复读同一文件。
    限制为一次，保留「已保存源忽略未保存草稿」这条行为。
    """
    real = PlaytestTab.refresh_tab
    seen = {"saved": 0}

    def limited(self: PlaytestTab, data: dict[str, Any]) -> None:
        if self.is_mounted and self._source_value() == _SAVED_SOURCE:
            seen["saved"] += 1
            if seen["saved"] > 1:
                return
        real(self, data)

    monkeypatch.setattr(PlaytestTab, "refresh_tab", limited)
