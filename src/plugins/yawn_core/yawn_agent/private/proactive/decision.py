# ruff: noqa: TID252, PLR2004
"""模型输入与决策协议。QQ 和 Telegram 只接受能对应本次候选的一条纯文本提议。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from ..delivery import plan_private_reply
from ..schedule import parse
from ..turn_taking import parse_silence
from .feedback import OUTCOME_LABELS, peek

if TYPE_CHECKING:
    from datetime import datetime

    from .candidates import Candidate
    from .gates import Facts
    from .policy import OfferSettings

SendStatus = Literal["sent", "failed", "cancelled", "delivery_unknown"]

# 提议回合里模型用来说“这次问的是第几件”的标记；【提议:无】表示这次不问。
_PICK_RE = re.compile(r"【\s*提议\s*[:：]\s*([^】]{0,40})】")

OFFER_ALLOWED_TOOLS = frozenset({"recall", "my_status", "group_recent"})


@dataclass(slots=True)
class OfferResult:
    status: str
    text: str = ""
    picks: list[int] = field(default_factory=list)

    def after_send(self, status: SendStatus) -> OfferResult:
        if status == "sent":
            return OfferResult("sent", self.text, self.picks)
        if status == "delivery_unknown":
            return OfferResult("delivery_unknown", picks=self.picks)
        return OfferResult(status)


def _ago(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return "还没聊过"
    minutes = int((now - moment).total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)} 分钟前"
    if minutes < 60 * 24:
        return f"{minutes // 60} 小时前"
    return f"{minutes // (60 * 24)} 天前"


def notice_payload(
    candidates: list[Candidate],
    settings: OfferSettings,
    facts: Facts,
    now: datetime,
    record: dict[str, Any],
) -> dict[str, Any]:
    """提议回合 user 通知里的 JSON（资料，不是指令）。"""

    data = peek(record)
    payload: dict[str, Any] = {
        "now": f"{now:%m-%d %H:%M}",
        "last_chat": _ago(facts.last_chat_at, now),
        "things": [item.view(index) for index, item in enumerate(candidates, start=1)],
        "ask_at_most": int(settings.max_items_per_offer),
        "may_skip": bool(settings.allow_model_skip),
    }
    recent = [row for row in data["log"] if row.get("status") == "sent"][-2:]
    if recent:
        payload["you_asked_before"] = [
            {
                "when": _ago(parse(row.get("at")), now),
                "about": [str(i.get("what") or "") for i in row.get("items", [])][:2],
                "result": OUTCOME_LABELS.get(
                    str(row.get("outcome")),
                    "回过话" if row.get("replied_at") else "还没回复",
                ),
            }
            for row in recent
        ]
    return payload


def decide(raw: str | None, payload: dict[str, Any]) -> OfferResult:  # noqa: PLR0911
    """不能把缺失、冲突或越界的选择猜成第一项，否则会关联到无关的待办。"""
    silence = parse_silence(raw or "")
    if silence.silent:
        return OfferResult("skipped" if payload["may_skip"] else "failed")
    matches = list(_PICK_RE.finditer(silence.text))
    if len(matches) != 1:
        return OfferResult("failed")
    selection = matches[0][1].strip()
    if selection in {"无", "不问", "none", "0"}:
        return OfferResult("skipped" if payload["may_skip"] else "failed")
    parts = re.split(r"[,，、\s]+", selection)
    if not all(part.isdecimal() for part in parts):
        return OfferResult("failed")
    picks = list(dict.fromkeys(int(part) for part in parts))
    if len(picks) > payload["ask_at_most"] or any(
        i < 1 or i > len(payload["things"]) for i in picks
    ):
        return OfferResult("failed")
    body = _PICK_RE.sub("", silence.text).strip()
    if (
        "【提议" in body
        or "[CQ:" in body
        or "【不回】" in (raw or "")
        or "【等他说完】" in (raw or "")
    ):
        return OfferResult("failed")
    _, items = plan_private_reply(body, text_only=True)
    text = "\n".join(item.value for item in items).strip()
    if not text or len(text) > 4096:
        return OfferResult("failed")
    return OfferResult("ready", text, picks)
