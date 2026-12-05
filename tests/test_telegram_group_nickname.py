"""Group-only affinity nickname through the Telegram command dispatcher."""

import importlib
from typing import Any

import pytest
from sqlalchemy import select
from test_telegram_group_transport import GROUP_ID, TELEGRAM_ID, core, group_harness

__all__ = ["core", "group_harness"]


@pytest.mark.asyncio
async def test_public_affinity_nickname_only_applies_to_own_active_group(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, factory, ask, role, _ = group_harness
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")

    def no_private_access(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("public nickname accessed private affinity data")

    for method in ("load", "update", "user_files"):
        monkeypatch.setattr(plugin.store, method, no_private_access)
    assert not await ask("/叫我@AnotherBot 小竹")
    assert not await ask("/叫我 小竹", anonymous=True)
    assert "尚未解锁" in await ask("/叫我 小竹")
    user, group, member = (models[key] for key in ("BotUser", "BotGroup", "UserGroup"))
    other_platform_id, private_balance = -99917, 9999
    async with factory.begin() as db:
        owner = (
            await db.scalars(select(user).where(user.platform == "telegram"))
        ).one()
        uid = owner.user_id
        owner.affinity = private_balance
        gid = await db.scalar(
            select(group.group_id).where(group.platform == "telegram")
        )
        db.add_all(
            [
                user(user_id=TELEGRAM_ID),
                group(group_id=GROUP_ID),
            ]
        )
        await db.flush()
        db.add(
            member(
                user_id=TELEGRAM_ID,
                group_id=GROUP_ID,
                group_nickname="QQ 名片",
                group_affinity_nickname="QQ 保留值",
            )
        )
    assert "尚未解锁" in await ask("/叫我 小竹")  # personal affinity does not count
    async with factory.begin() as db:
        (await db.get(member, (gid, uid))).group_affinity = 900
    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/叫我 小竹")
    assert "已开启" in await ask("/群管理 开启 签到")
    assert "不适合" in await ask("/叫我 @entiregroup")
    assert "已设为「小竹」" in await ask("/叫我@YawnBot 小竹")
    assert "「小竹」" in await ask("/叫我")
    assert "小竹" not in await ask("/叫我", group_id=other_platform_id)
    assert "小竹" not in await ask("/叫我", sender_id=44444)

    monkeypatch.setattr(
        plugin.perks, "interact_reply", lambda *_args, name: f"互动称呼：{name}"
    )
    assert "互动称呼：小竹" in await ask("/摸头")
    assert "已清除" in await ask("/叫我 清除")
    assert "互动称呼：你" in await ask("/摸头")
    async with factory() as db:
        assert (await db.get(user, uid)).affinity == private_balance
        qq = await db.get(member, (GROUP_ID, TELEGRAM_ID))
        assert qq.group_nickname == "QQ 名片"
        assert qq.group_affinity_nickname == "QQ 保留值"
        assert (await db.get(member, (gid, uid))).group_affinity_nickname is None
