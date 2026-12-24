"""平台共用的出站限制、确认状态和可持久化回执。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_OUTBOUND_SEGMENTS = 12
MAX_OUTBOUND_TEXT_CHARS = 4_000
DELIVERY_CONFIRMED_SUCCESS = "confirmed_success"
DELIVERY_CONFIRMED_FAILURE = "confirmed_failure"
DELIVERY_UNKNOWN = "unknown"
DELIVERY_DEGRADED_SUCCESS = "degraded_success"


@dataclass(frozen=True, slots=True)
class SendResult:
    sent: bool
    message_id: int | None
    normalized_text: str
    segment_types: tuple[str, ...]
    message_type: str = "text"
    outcome: str = "success"
    delivery_state: str = DELIVERY_CONFIRMED_SUCCESS
    degraded_from: str | None = None
    segments: tuple[dict[str, Any], ...] = ()
    reply_chain: tuple[dict[str, Any], ...] = ()
    forward_tree: tuple[dict[str, Any], ...] = ()
    media_refs: tuple[dict[str, Any], ...] = ()

    @property
    def ends_turn(self) -> bool:
        """成功或投递未知都必须终止本轮，避免回执丢失后重复发送。"""

        return self.delivery_state in {
            DELIVERY_CONFIRMED_SUCCESS,
            DELIVERY_DEGRADED_SUCCESS,
            DELIVERY_UNKNOWN,
        }

    @property
    def may_have_delivered(self) -> bool:
        """unknown 表示消息可能已经被平台接收。"""

        return self.delivery_state != DELIVERY_CONFIRMED_FAILURE

    def storage_payload(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "text": self.normalized_text,
            "message_type": self.message_type,
            "outcome": self.outcome,
            "delivery_state": self.delivery_state,
            "degraded_from": self.degraded_from,
            "segments": list(self.segments),
            "reply_chain": list(self.reply_chain),
            "forward_tree": list(self.forward_tree),
            "media_refs": list(self.media_refs),
        }
