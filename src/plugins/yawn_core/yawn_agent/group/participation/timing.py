"""只用时间、说话人和角色估计接话空隙，不读取消息正文。"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import TYPE_CHECKING

from src.plugins.yawn_core.yawn_agent.context.history import CONTEXT_CLUSTER_GAP_MINUTES
from src.plugins.yawn_core.yawn_agent.group.turn_intake import COALESCE_WINDOW_SECONDS
from src.plugins.yawn_core.yawn_agent.prompts.persona import effective_persona_card
from src.plugins.yawn_core.yawn_agent.speech.emotion import emotion_context_state

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig

# 经验初值，单位为秒。跟着群里的轮换速度等一会儿，也给同一人补完下一句的时间。
MIN_PAUSE = 6.0
MAX_PAUSE = 36.0
SAMPLE_SIZE = 16
_MIN_TURNS = 2
_PAIR = 2
_MAX_GAP = CONTEXT_CLUSTER_GAP_MINUTES * 60
_MOOD_WEIGHTS = {
    "warm": 0.12,
    "amused": 0.15,
    "curious": 0.10,
    "concerned": -0.15,
    "guarded": -0.50,
    "irritated": -0.65,
}


@dataclass(frozen=True, slots=True)
class Pace:
    """最近一个对话簇。Bot 连续分条合为一轮，不计入真人轮换间隔。"""

    people: int
    turns: int
    bot_turns: int
    median_gap: float | None
    continuing: bool

    @property
    def pause(self) -> float:
        if self.median_gap is None:
            return COALESCE_WINDOW_SECONDS
        seconds = min(MAX_PAUSE, max(MIN_PAUSE, self.median_gap * 0.75))
        if self.continuing or self.people == 1:
            seconds = max(seconds, COALESCE_WINDOW_SECONDS)
        return seconds

    @property
    def weight(self) -> float:
        if self.turns < _MIN_TURNS:
            return 0.0
        # 一人分段讲述、两人快速来回、Bot 已占了不少话轮，各自少插一句。
        audience = 0.45 if self.people == 1 else 1.0
        if (
            self.people == _PAIR
            and self.median_gap is not None
            and self.median_gap < COALESCE_WINDOW_SECONDS
        ):
            audience = 0.65
        return audience * self.turns / (self.turns + self.bot_turns)

    def summary(self) -> dict[str, int | float | bool | None]:
        return {
            "people": self.people,
            "turns": self.turns,
            "bot_turns": self.bot_turns,
            "median_gap_s": round(self.median_gap, 1)
            if self.median_gap is not None
            else None,
            "pause_s": round(self.pause, 1),
            "continuing": self.continuing,
        }


def measure_pace(rows: Sequence[tuple[datetime, int, str]]) -> Pace:
    """输入按时间倒序。连续短消息只贡献一次发言，跨话题的旧消息不抬高热度。"""
    people: set[int] = set()
    gaps: list[float] = []
    turns = bot_turns = 0
    continuing = False
    newer: datetime | None = None
    last: int | None = None
    for at, user_id, role in rows[:SAMPLE_SIZE]:
        gap = max((newer - at).total_seconds(), 0.0) if newer else 0.0
        if gap > _MAX_GAP:
            break
        if role == "bot":
            if last is not None or newer is None:
                bot_turns += 1
            last = None
        else:
            people.add(user_id)
            if last == user_id and gap <= COALESCE_WINDOW_SECONDS:
                if turns == 1 and not bot_turns:
                    continuing = True
            else:
                if last is not None:
                    gaps.append(gap)
                turns += 1
            last = user_id
        newer = at
    return Pace(
        len(people), turns, bot_turns, median(gaps) if gaps else None, continuing
    )


def mood_weight(config: GroupAgentConfig, now: datetime, actor: int | None) -> float:
    """与对话共用情绪衰减和成员边界。不会把对甲的不耐烦带给乙。"""
    mood = emotion_context_state(
        getattr(config, "emotion_state", None),
        actor=actor,
        now=now,
        expressiveness=effective_persona_card(config).expressiveness,
    )
    return 1.0 + _MOOD_WEIGHTS.get(mood.get("label", ""), 0.0) * float(
        mood.get("expression_intensity", 0.0)
    )
