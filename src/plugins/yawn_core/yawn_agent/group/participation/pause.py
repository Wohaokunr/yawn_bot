"""群里有人继续说就重等。定时器只在等待阶段可取消，绝不取消进行中的投递。"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from contextlib import contextmanager
from typing import TYPE_CHECKING

from src.plugins.yawn_core.yawn_agent.runtime.log import dbg_exc

from .timing import MIN_PAUSE

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from .window import Window

_MAX_ROOMS = 256
_PROBE_SECONDS = 60
_waiting: dict[int, asyncio.Task[None]] = {}
_running: set[asyncio.Task[None]] = set()
_watchers: dict[int, set[asyncio.Event]] = {}
_probes: OrderedDict[int, float] = OrderedDict()


def interrupt(group_id: int) -> None:
    for changed in _watchers.pop(group_id, ()):
        changed.set()
    task = _waiting.pop(group_id, None)
    if task is not None:
        task.cancel()


@contextmanager
def watch(group_id: int) -> Iterator[asyncio.Event]:
    """包括未落库的消息。新消息只作废草稿，不取消已开始的发送。"""
    changed = asyncio.Event()
    watchers = _watchers.setdefault(group_id, set())
    watchers.add(changed)
    try:
        yield changed
    finally:
        watchers.discard(changed)
        if not watchers and _watchers.get(group_id) is watchers:
            _watchers.pop(group_id)


def try_probe(group_id: int) -> bool:
    """只限制活跃插话的模型调用。群里有很多短停顿时，每分钟至多判断一次。"""
    now = time.monotonic()
    if group_id in _probes and now - _probes[group_id] < _PROBE_SECONDS:
        return False
    _probes[group_id] = now
    _probes.move_to_end(group_id)
    if len(_probes) > _MAX_ROOMS:
        _probes.popitem(last=False)
    return True


def schedule(
    group_id: int,
    read: Callable[[], Awaitable[Window | None]],
    participate: Callable[[Window], Awaitable[None]],
) -> None:
    """等最小空隙后才读一次节奏。等待剩余时间时无数据库连接、无群锁。"""
    interrupt(group_id)
    if len(_running) >= _MAX_ROOMS:
        return

    async def wait() -> None:
        try:
            loop = asyncio.get_running_loop()
            start = loop.time()
            await asyncio.sleep(MIN_PAUSE)
            window = await read()
            if window is None or not window.pace.weight:
                return
            remaining = window.pace.pause - (loop.time() - start)
            if remaining > 0:
                await asyncio.sleep(remaining)
            _waiting.pop(group_id, None)
            await participate(window)
        except Exception:  # noqa: BLE001
            dbg_exc(f"群 {group_id} 等待插话间隙失败")
        finally:
            if _waiting.get(group_id) is asyncio.current_task():
                _waiting.pop(group_id, None)

    task = asyncio.create_task(wait())
    _waiting[group_id] = task
    _running.add(task)
    task.add_done_callback(_running.discard)


async def shutdown() -> None:
    for group_id in _waiting.keys() | _watchers.keys():
        interrupt(group_id)
    _probes.clear()
    if _running:
        await asyncio.gather(*_running, return_exceptions=True)
