"""pytest 引导：把仓库根加入 sys.path，并使 UI 测试共用一个编辑器进程。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest_asyncio

from tools.rpg_module_editor.app import ModuleEditorApp
from tools.rpg_module_editor.tests.harness import YUZHAI, RunningEditor

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def yuzhai_editor() -> AsyncIterator[RunningEditor]:
    app = ModuleEditorApp(initial_path=YUZHAI)
    app.animation_level = "none"
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0)
        editor = RunningEditor(app, pilot)
        yield editor


@pytest_asyncio.fixture(loop_scope="module")
async def editor(yuzhai_editor: RunningEditor) -> RunningEditor:
    await yuzhai_editor.reset()
    return yuzhai_editor
