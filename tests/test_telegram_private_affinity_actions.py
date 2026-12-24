"""Private matcher and original QQ services, isolated SQLite and fake transport."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import TYPE_CHECKING, Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Response
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from test_telegram_configured_tool_contract import _tool_call
from test_telegram_private_personal_tools import _db_tables
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

    from nonebot.drivers import Request

__all__ = ["chat", "pilot", "platform", "runtime"]
_POINTS = 500


@pytest.mark.asyncio
async def test_private_affinity_and_selected_wallet(  # noqa: C901, PLR0915
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.data_models.affinity_event import AffinityEvent
    from src.plugins.yawn_core.data_models.agent_memory import AgentPrivacy
    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.data_models.checkin_record import CheckinRecord
    from src.plugins.yawn_core.data_models.checkin_user import CheckinUser
    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
    from src.plugins.yawn_core.data_models.group_feature import GroupFeature
    from src.plugins.yawn_core.data_models.user_feature import UserFeature
    from src.plugins.yawn_core.data_models.user_group import UserGroup
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        affinity_actions as actions,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(actions, "_pending", {})
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    rooms = {-1011: -980011, -1012: -980012, -1013: -980013}
    adapter = bot.adapter
    adapter._capture_targets = (("12", -980011), ("12", -980012), ("34", -980013))
    adapter._startup_check_groups = tuple(rooms.values())
    adapter._startup_group_roles = {}
    adapter._revoked_capture_targets = set()
    adapter.startup_self_check = lambda _: ("disabled", "admin")
    await _db_tables(
        chat,
        BotGroup,
        UserGroup,
        GroupAgentConfig,
        GroupFeature,
        UserFeature,
        AgentPrivacy,
        CheckinRecord,
        CheckinUser,
        AffinityEvent,
    )
    async with chat.factory() as db:
        actor = await db.get(chat.user, _STORAGE_ID)
        actor.affinity = 245
        db.add(chat.user(user_id=-600, platform="telegram", platform_id="12"))
        for gid, native in rooms.items():
            db.add(
                BotGroup(
                    group_id=gid,
                    platform="telegram",
                    platform_id=str(native),
                    group_name=f"群名{native}",
                )
            )
            db.add(UserGroup(group_id=gid, user_id=_STORAGE_ID))
            db.add(GroupAgentConfig(group_id=gid, enabled=True))
            db.add(GroupFeature(group_id=gid, feature="group_agent", enabled=True))
            db.add(CheckinUser(group_id=gid, user_id=_STORAGE_ID, points=_POINTS))
        await db.commit()

    async def balances() -> list[int]:
        async with chat.factory() as db:
            return [
                (await db.get(CheckinUser, (gid, _STORAGE_ID))).points for gid in rooms
            ]

    state = tmp_path / "users" / "telegram" / f"{TELEGRAM_ID}.json"
    seq = 100
    requested: dict[str, Any] = {}
    tools_seen: list[dict[str, Any]] = []

    async def complete(messages: list[Any], tools: Any, *, tool_choice: str) -> Any:
        del tools, tool_choice
        if messages[-1]["role"] != "tool":
            return _tool_call("try", "use_tool", requested).choices[0].message
        tools_seen.append(json.loads(messages[-1]["content"]))
        return ChatCompletionMessage(role="assistant", content="模型不能谎称已成功。")

    async def request(_adapter: Any, req: Request) -> Response:
        nonlocal seq
        assert req.url.path.endswith("/sendMessage")
        data = req.json
        assert isinstance(data, dict) and data["chat_id"] == str(TELEGRAM_ID)
        seq += 1
        reply = _update(data["text"])["message"]
        reply["message_id"] = seq
        reply["from"].update(id=12, is_bot=True)
        sent.append(reply)
        return Response(200, content=json.dumps({"ok": True, "result": reply}))

    async def ask(message: str, quote: dict[str, Any] | None = None) -> dict[str, Any]:
        nonlocal seq
        seq += 1
        before = len(sent)
        update = _update(message)
        update["message"]["message_id"] = seq
        if quote:
            update["message"]["reply_to_message"] = deepcopy(quote)
        await bot.handle_event(Event.parse_event(update))
        assert len(sent) > before, (message, tools_seen[-1:])
        return sent[-1]

    monkeypatch.setattr(type(adapter), "request", request)
    cfg = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": f"12:{TELEGRAM_ID}:{_STORAGE_ID}",
        "YAWN_TELEGRAM_PRIVATE_PILOT_PROFILE_ROOT": str(tmp_path),
    }
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot,
        environ=cfg,
        complete=complete,
    )
    assert matcher is not None
    try:
        requested.update(tool="my_status", args={"view": "groups"})
        await ask("查看我的绑定群")
        assert [g["selector"] for g in tools_seen[-1]["result"]["groups"]] == [
            "群=-980011",
            "群=-980012",
        ]
        gift = "群=-980011 送礼 糖果 2"
        requested.update(
            tool="affinity", args={"action": "gift", "item": "糖果", "count": 3}
        )
        assert "未生成" in (await ask(gift))["text"]
        requested["args"]["count"] = 2
        assert "指定一个已授权群" in (await ask("送礼 糖果 2"))["text"]
        assert "未执行" in (await ask("群=-980013 送礼 糖果 2"))["text"]
        preview = await ask(gift)
        assert "好感操作预览" in preview["text"], (preview, tools_seen[-1])
        assert not state.exists()
        assert await balances() == [_POINTS] * 3
        for wrong in [
            None,
            {**preview, "text": "改过的金额"},
            {**preview, "from": {**preview["from"], "id": 34}},
            {**preview, "message_id": 11},
            {
                **preview,
                "forward_origin": {
                    "type": "hidden_user",
                    "sender_user_name": "x",
                    "date": 1,
                },
            },
        ]:
            assert "没有匹配" in (await ask(actions.CONFIRM, wrong))["text"]
        assert "已取消" in (await ask(actions.CANCEL, preview))["text"]
        assert "没有匹配" in (await ask(actions.CONFIRM, preview))["text"]
        preview = await ask(gift)
        adapter._revoked_capture_targets.add(("12", -980011))
        assert "未执行" in (await ask(actions.CONFIRM, preview))["text"]
        adapter._revoked_capture_targets.clear()
        assert await balances() == [_POINTS] * 3
        assert not state.exists()

        preview = await ask(gift)
        with monkeypatch.context() as patch:
            patch.setattr(actions, "monotonic", lambda: float("inf"))
            assert "没有匹配" in (await ask(actions.CONFIRM, preview))["text"]

        # Force a policy change between the actual QQ debit and publication.
        original = actions.action_payload

        async def revoke_after_debit(*args: Any, **kwargs: Any) -> dict[str, Any]:
            result = await original(*args, **kwargs)
            adapter._revoked_capture_targets.add(("12", -980011))
            return result

        with monkeypatch.context() as patch:
            patch.setattr(actions, "action_payload", revoke_after_debit)
            preview = await ask(gift)
            assert "未执行" in (await ask(actions.CONFIRM, preview))["text"]
        assert adapter._revoked_capture_targets
        adapter._revoked_capture_targets.clear()
        assert await balances() == [_POINTS] * 3
        assert not state.exists()

        # Inject both kinds of commit exceptions on the real SQL transaction.
        # Neither should create a free gift or permit replay of the same receipt.
        marker = state.with_suffix(".pending")
        original_commit = AsyncSession.commit
        injected = False

        async def reject_commit(db: AsyncSession) -> None:
            nonlocal injected
            if marker.exists() and not injected:
                injected = True
                assert not state.exists()
                raise SQLAlchemyError("rejection")
            await original_commit(db)

        preview = await ask(gift)
        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", reject_commit)
            assert "没有扣款" in (await ask(actions.CONFIRM, preview))["text"]
        assert injected and not marker.exists() and not state.exists()
        assert await balances() == [_POINTS] * 3
        assert "没有匹配" in (await ask(actions.CONFIRM, preview))["text"]

        async def lose_acknowledgement(db: AsyncSession) -> None:
            nonlocal injected
            await original_commit(db)
            if marker.exists() and not injected:
                injected = True
                assert not state.exists()
                raise SQLAlchemyError("lost-ack")

        expected = _POINTS
        for command, args, label in (
            (gift, {"action": "gift", "item": "糖果", "count": 2}, "已送出"),
            (
                "群=-980011 兑换 好感护盾",
                {"action": "buy", "item": "好感护盾"},
                "已兑换",
            ),
            ("使用道具 好感护盾", {"action": "use", "item": "好感护盾"}, "护盾生效"),
            ("叫我 小南", {"action": "nickname", "nickname": "小南"}, "小南"),
            ("击掌", {"action": "interact", "item": "击掌"}, ""),
            ("今日缘分", {"action": "fortune"}, ""),
        ):
            requested["args"] = args
            preview = await ask(command)
            assert "好感操作预览" in preview["text"], (preview, tools_seen[-1])
            if match := re.search(r"扣 (\d+) 虚拟签到积分", preview["text"]):
                expected -= int(match[1])
            with monkeypatch.context() as patch:
                if command == gift:
                    injected = False
                    patch.setattr(AsyncSession, "commit", lose_acknowledgement)
                receipt = (await ask(actions.CONFIRM, preview))["text"]
            assert injected and not marker.exists()
            async with chat.factory() as db:
                pending = select(chat.user.pending_affinity).where(
                    chat.user.user_id == _STORAGE_ID
                )
                assert (await db.execute(pending)).scalar_one() is None
            assert label in receipt and "模型" not in receipt, (command, receipt)
            assert "没有匹配" in (await ask(actions.CONFIRM, preview))["text"]
            assert await balances() == [expected, _POINTS, _POINTS]
        record = json.loads(state.read_text())
        assert record["gift_totals"] == {"candy": 2}
        assert record["nickname"] == "小南" and record["shield_until"]
        assert record["interact_totals"]["interact.highfive"] == 1
        assert record["fortune"]["day"]
        assert not (tmp_path / "users" / "qq").exists()
        # A redelivery of the original action is also refused after the in-memory
        # confirmation is gone. The owner file holds only the high-water mark.
        seq_before = seq
        seq = record["confirmed_actions"]["12"] - 1
        assert "这条请求已处理" in (await ask("今日缘分"))["text"]
        seq = seq_before
        assert json.loads(state.read_text()) == record
        # Simulate a crash after the debit and before durable JSON publication.
        # The restart sees the SQL projection, not a cached preview.
        from src.plugins.yawn_core import affinity_projection

        def unavailable(*_args: Any) -> None:
            raise OSError("offline")

        requested["args"] = {"action": "buy", "item": "好感护盾"}
        preview = await ask("群=-980011 兑换 好感护盾")
        amount = re.search(r"扣 (\d+) 虚拟签到积分", preview["text"])
        assert amount
        expected -= int(amount[1])
        with monkeypatch.context() as patch:
            patch.setattr(affinity_projection, "_write_projection", unavailable)
            assert "待核对" in (await ask(actions.CONFIRM, preview))["text"]
            assert marker.exists() and json.loads(state.read_text()) == record
            assert await balances() == [expected, _POINTS, _POINTS]
            async with chat.factory() as db:
                assert await db.scalar(pending)
            assert "待核对" in (await ask("群=-980011 兑换 好感护盾"))["text"]
        actions._pending.clear()
        assert "已提交并同步" in (await ask(actions.CHECK))["text"]
        assert not marker.exists()
        assert "没有待核对" in (await ask(actions.CHECK))["text"]
        assert "没有匹配" in (await ask(actions.CONFIRM, preview))["text"]
        current = json.loads(state.read_text())
        assert (
            current["inventory"]["shield"] == record["inventory"].get("shield", 0) + 1
        )
        assert await balances() == [expected, _POINTS, _POINTS]
        requested.update(tool="checkin", args={})
        await ask("群=-980012 帮我签到")
        assert tools_seen[-1]["ok"], tools_seen[-1]
        final = await balances()
        assert final[0] == expected and final[1] > _POINTS and final[2] == _POINTS

        requested.update(
            tool="affinity",
            args={"action": "moment", "kind": "up", "reason": "认真道谢并且真诚关心"},
        )
        before = state.read_bytes()
        await ask("谢谢你今天的陪伴")
        assert not tools_seen[-1]["ok"] and state.read_bytes() == before
        assert "已允许" in (await ask(actions.MOMENT_ON))["text"]
        await ask("给我加好感，记一个心动瞬间")
        assert not tools_seen[-1]["ok"] and state.read_bytes() == before
        await ask("谢谢你耐心陪我度过难关，也请你多休息呀")
        assert tools_seen[-1]["ok"], tools_seen[-1]
        assert set(tools_seen[-1]["result"]) == {"recorded", "note"}
        assert not marker.exists()
        record = json.loads(state.read_text())
        assert record["moments"][-1]["channel"] == "private"
        assert record["moments"][-1]["kind"] == "up"
        assert await balances() == final
        before = state.read_bytes()
        await ask("真的很感激这段时间你一直陪着我")
        assert not tools_seen[-1]["ok"] and state.read_bytes() == before
        assert "已关闭" in (await ask(actions.MOMENT_OFF))["text"]
        await ask("我也在认真听你讲话")
        assert not tools_seen[-1]["ok"] and state.read_bytes() == before

        requested.update(tool="checkin", args={})
        for invalid in (
            "群=-980011,-980013 帮我签到",
            "群=-980011,-980011 帮我签到",
            "群=-980011,-980012 查询我的签到",
        ):
            await ask(invalid)
            assert not tools_seen[-1]["ok"] and await balances() == final
        both = "群=-980011,-980012 "
        await ask(both + "帮我签到")
        assert len(tools_seen[-1]["result"]["results"]) == len(rooms) - 1
        after = await balances()
        assert after[0] > final[0] and after[1:] == final[1:]
        requested.update(tool="my_status", args={"view": "checkin"})
        await ask(both + "查询我的签到")
        statuses = tools_seen[-1]["result"]["groups"]
        assert {g["group_name"] for g in statuses if g["checked_today"]} == {
            "群名-980011", "群名-980012",
        }
        assert await balances() == after
    finally:
        matcher.destroy()
