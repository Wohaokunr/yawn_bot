"""Shared precedence for explicit calls to the group Agent."""

from dataclasses import dataclass

EXPLICIT_WAKE_WORDS = ("小助手", "群聊agent", "群聊 agent", "yawn")


@dataclass(frozen=True, slots=True)
class TriggerDecision:
    respond: bool
    source: str | None
    mentioned: bool = False
    replied: bool = False
    wake_word: bool = False

    @property
    def signals(self) -> dict[str, bool]:
        return {
            "mention": self.mentioned,
            "reply": self.replied,
            "wake_word": self.wake_word,
        }


def decide_explicit_group_trigger(
    *,
    mentioned: bool,
    replied: bool,
    wake_word: bool,
    reply_enabled: bool,
    wake_enabled: bool,
) -> TriggerDecision:
    source = None
    if mentioned:
        source = "mention"
    elif reply_enabled and replied:
        source = "reply"
    elif wake_enabled and wake_word:
        source = "wake_word"
    return TriggerDecision(source is not None, source, mentioned, replied, wake_word)
