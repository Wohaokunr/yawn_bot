"""仅有文本通道时的发言决策与长度限制。"""

from __future__ import annotations

from src.plugins.yawn_core.yawn_agent.runtime.execution_trace import trace_event
from src.plugins.yawn_core.yawn_agent.stickers.markup import (
    has_sticker_markup,
    sticker_names,
    strip_sticker_markup,
)

from .plan import SpeechPlan, SpeechStyle, speech_plan_from_text
from .quality import finalize_speech_plan
from .receipt import MAX_OUTBOUND_TEXT_CHARS


def prepare_text(  # noqa: PLR0913
    text: str,
    *,
    speech_scene: str = "conversation",
    speech_style: SpeechStyle | None = None,
    speech_user_text: str = "",
    recent_speech: tuple[str, ...] | list[str] = (),
    speech_autofix: bool = True,
    trace_speech: bool = True,
) -> tuple[str, SpeechPlan]:
    """校验纯文本并保留决策信息，交给平台编码。"""

    if has_sticker_markup(text):
        # 纯文本通道发不了表情包：去掉标记，只剩标记时退回文字表情 [名字]。
        names = sticker_names(text)
        text = strip_sticker_markup(text) or (f"[{names[0]}]" if names else "")
    plan = finalize_speech_plan(
        speech_plan_from_text(text, scene=speech_scene, style=speech_style),
        user_text=speech_user_text,
        recent_texts=recent_speech,
        autofix=speech_autofix,
    )
    if trace_speech:
        trace_event(
            "speech",
            "发言决策",
            status="planned" if plan.should_speak else "skipped",
            output=plan.trace_payload(),
        )
    bounded = str(plan.text)
    if not bounded:
        msg = "消息文本不能为空"
        raise ValueError(msg)
    if len(bounded) > MAX_OUTBOUND_TEXT_CHARS:
        bounded = bounded[:MAX_OUTBOUND_TEXT_CHARS]
    return bounded, plan
