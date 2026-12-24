"""Only approved labels from the exact private sticker index reach search."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from test_telegram_private_history import platform, setup

__all__ = ["platform", "setup"]


def _row(sticker_id: str, name: str, **extra: object) -> dict[str, Any]:
    return {
        "id": sticker_id,
        "file": f"{sticker_id}.png",
        "name": name,
        "status": "active",
        "enabled": True,
        **extra,
    }


def _seed(root: Path, rows: list[dict[str, Any]], **index: object) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for row in rows:
        (root / row["file"]).write_bytes(b"unused synthetic image")
    content = root / "index.json"
    content.write_text(json.dumps({"stickers": rows, **index}), encoding="utf-8")
    return content


@pytest.mark.asyncio
async def test_query_reuses_shared_ranking_with_only_own_approved_labels(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import sticker_send
    from src.plugins.yawn_core.yawn_agent.private import (
        sticker_tool as private_sticker_tool,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings

    _, key, _ = setup
    own = key()
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    monkeypatch.setattr(private_sticker_tool, "load_settings", StickerSettings)
    qq = Mock(side_effect=AssertionError("must not use QQ index as a fallback"))
    monkeypatch.setattr(private_sticker_tool, "available_stickers", qq)
    root = sticker_send.telegram_private_sticker_root(own)
    assert root is not None
    _seed(tmp_path / "reactions", [_row("qq", "QQ挥手")])
    for other in (key(bot_id=99), key(native_id="24"), key(storage_id=-4)):
        foreign_root = sticker_send.telegram_private_sticker_root(other)
        assert foreign_root is not None
        _seed(foreign_root, [_row("alien", "其他账号挥手")])
    index = _seed(
        root,
        [
            _row("long_wave", "挥手笑", aliases=["打个招呼"]),
            _row("exact_wave", "挥手", tags=["问候", "123456789", "exact_wave"]),
            _row("pending", "待审核挥手", status="pending"),
            _row("disabled", "停用挥手", enabled=False),
            _row("group", "群挥手", groups=[121]),
            _row("native_group", "Telegram群挥手", groups=[-123]),
            _row("pack_item", "合集挥手", packs=["group1"]),
            _row(
                "photo",
                "私密细节",
                description="未投影描述",
                ai={"text": "未投影图中文字"},
            ),
            _row("filename", "filename.png", aliases=["挥手"]),
            _row("mislabel", "内部内容", aliases=["挥手"], origin={"via": "group"}),
        ],
        packs=[{"id": "group1", "name": "仅限群聊", "groups": [-123]}],
    )
    before = _read_bytes(index)
    actual_open = Path.open

    def without_images(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.suffix == ".png":
            pytest.fail("metadata search must not read image bytes")
        return actual_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", without_images)
    current = AsyncMock(return_value=own)

    async def search(query: str) -> list[dict[str, Any]]:
        result = await private_sticker_tool.scoped_sticker_search(
            own, {"action": "search", "query": query}, current_scope=current
        )
        assert set(result) == {"action", "found", "next"}
        return result["found"]

    assert await search("挥手") == [
        {"name": "挥手", "tags": ["问候"]},
        {"name": "挥手笑", "tags": []},
    ]
    assert await search("打个招呼") == [{"name": "挥手笑", "tags": []}]
    assert await search("未投影") == []
    assert _read_bytes(index) == before
    qq.assert_not_called()


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes()


@pytest.mark.asyncio
async def test_search_rechecks_authorization_and_never_dispatches_other_actions(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.private import (
        sticker_tool as private_sticker_tool,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings
    from src.plugins.yawn_core.yawn_agent.tools.args import (
        ERROR_INVALID_ARGS,
        ERROR_PERMISSION,
        ToolError,
    )

    _, key, _ = setup
    own = key()
    allowed = StickerSettings()
    monkeypatch.setattr(private_sticker_tool, "load_settings", lambda: allowed)
    index_read = Mock(return_value=[])
    monkeypatch.setattr(
        private_sticker_tool, "read_scoped_private_stickers", index_read
    )
    call = {"action": "search", "query": "挥手"}
    for other in (None, key(bot_id=99), key(native_id="24"), key(storage_id=-4)):
        with pytest.raises(ToolError) as rejected:
            await private_sticker_tool.scoped_sticker_search(
                own, call, current_scope=AsyncMock(return_value=other)
            )
        assert rejected.value.code == ERROR_PERMISSION
    enabled = AsyncMock(return_value=own)
    for args in (
        {"action": "mine"},
        {"action": "stats"},
        {"action": "steal"},
        {**call, "group": 123},
        {**call, "root": "other"},
    ):
        with pytest.raises(ToolError) as rejected:
            await private_sticker_tool.scoped_sticker_search(
                own, args, current_scope=enabled
            )
        assert rejected.value.code == ERROR_INVALID_ARGS
    enabled.assert_not_awaited()
    allowed.private_enabled = False
    with pytest.raises(ToolError) as disabled:
        await private_sticker_tool.scoped_sticker_search(
            own, call, current_scope=enabled
        )
    assert disabled.value.code == ERROR_PERMISSION
    index_read.assert_not_called()

    allowed.private_enabled = True
    current = AsyncMock(side_effect=[own, None])
    with pytest.raises(ToolError) as revoked:
        await private_sticker_tool.scoped_sticker_search(
            own, call, current_scope=current
        )
    assert revoked.value.code == ERROR_PERMISSION
    index_read.assert_called_once()
