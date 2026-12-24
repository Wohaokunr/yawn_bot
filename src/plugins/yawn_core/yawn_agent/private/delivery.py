# ruff: noqa: TID252, E501, C901, PLR0912, PLR0913, PLR0915, PLR2004, PERF401, PLW2901, TRY301
"""私聊回复的发送：节奏分条 + 表情包 + 虚拟电脑里的图片/文件。

与群聊同一套发言节奏（``speech_rhythm``）：模型开头写【节奏:整段/分条/连发/蹦字】，
用 ``|||`` 分条；这里只解析标记、按节奏算停顿，不按关键词猜情绪。

正文里还可以写三种标记，每个都单独成一条 QQ 消息：

- ``[表情:名字]``：表情包，只从“所有群可用”的库里挑（``available_stickers(None)``），
  受 ``StickerSettings.private_*`` 的开关、每人每日上限和冷却约束；对不上就去掉；
- ``[图片:sandbox:路径]``：他虚拟电脑里的图片，以 base64 发出；
- ``[文件:sandbox:路径]``：他虚拟电脑里的其他文件，``upload_private_file`` 上传。

发不出去的媒体退回成一句文字说明（“图表没发出去：…”），不让整轮沉默，也不假装发了。
返回实际送达部分的文字（媒体写成 ``[图片]`` 之类的占位），由调用方写进历史。
原生文字协议复用同一规划和回执，不转发 QQ 媒体，保留富文本由协议端自行渲染。

**打断**：传入 ``private_rhythm.InterruptWatch`` 时，逐条发送（包括条与条之间的停顿）
期间他又发来新消息，剩下的文字和表情包就不发了，也不出现在返回的 ``delivered`` 里，
所以不会进历史；虚拟电脑里的图片/文件是他要的东西，默认照发。条数上限用私聊自己的
``PRIVATE_AGENT_REPLY_MAX_PARTS``（见 ``private_rhythm``）。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from nonebot.adapters.onebot.v11 import Message, MessageSegment

from ..runtime.log import dbg, dbg_exc
from ..speech.format import normalize_qq_text
from ..speech.rhythm import _TAG_RE as _RHYTHM_TAG_RE
from ..speech.rhythm import (
    RHYTHM_AUTO,
    RhythmPlan,
    normalize_rhythm,
    parse_rhythm_markup,
    plan_text_rhythm,
    single_rhythm,
)
from ..stickers.library import (
    available_stickers,
    match_stickers,
    sticker_path,
    tag_counts,
)
from ..stickers.markup import _MARKER_RE as _STICKER_RE
from ..stickers.markup import sticker_instruction
from ..stickers.policy import load_settings as load_sticker_settings
from ..stickers.policy import (
    menu_entries,
    note_miss,
    note_private_sent,
    pick_sticker,
    private_scope,
)
from . import store
from .rhythm import (
    InterruptWatch,
    keep_media_on_interrupt,
    note_cut,
    note_delivery,
    private_rhythm_settings,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

MAX_MESSAGES = 6
MEDIA_PAUSE_SECONDS = 0.6
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_FILE_BYTES = 30 * 1024 * 1024
# 私聊表情包的发送记录与“最近发过”共用群聊的统计，用 0 作为私聊的伪群号。
PRIVATE_STICKER_SCOPE = 0
_MEDIA_RE = re.compile(
    r"[\[【]\s*(图片|image|文件|file)\s*[:：]\s*(sandbox:[^\]】\s]{1,300})\s*[\]】]",
    re.IGNORECASE,
)
_KIND = {"图片": "image", "image": "image", "文件": "file", "file": "file"}
# 原生文本不解析 Markdown，仅保护结构和代码例子，实际渲染、分片交给协议端。
_NATIVE_RICH_RE = re.compile(
    r"(?:`|</?[A-Za-z]|~~~|\]\(|\*\*|^[ \t]*(?:#{1,6}[ \t]|[>|]|[-+*][ \t]|\d+[.)][ \t]))",
    re.MULTILINE,
)
_CODE_LITERAL_RE = re.compile(
    r"^(?P<fence>(?P<marker>[`~])(?P=marker){2,})[^\n]*\n"
    r".*?(?:^(?P=fence)(?P=marker)*[ \t]*(?=\r?\n|\Z)|\Z)|`[^`\n]*`",
    re.MULTILINE | re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class OutItem:
    kind: str  # text | sticker | image | file
    value: str
    delay: float = 0.0


# ── 表情包闸门 ─────────────────────────────────────────────────────────────


def _sticker_usage(record: dict[str, Any], today: str) -> tuple[int, float]:
    flags = record.get("flags") or {}
    used = (
        int(flags.get("sticker_used") or 0) if flags.get("sticker_day") == today else 0
    )
    return used, float(flags.get("sticker_last") or 0.0)


def private_sticker_left(
    user_id: int, today: str, *, now_ts: float | None = None
) -> int:
    """这位用户此刻还能收几张表情包（关了/冷却中返回 0）。"""

    settings = load_sticker_settings()
    if not settings.enabled or not settings.private_enabled:
        return 0
    used, last = _sticker_usage(store.load(user_id), today)
    now_ts = time.time() if now_ts is None else now_ts
    if (
        settings.private_cooldown_seconds
        and now_ts - last < settings.private_cooldown_seconds
    ):
        return 0
    return max(min(_daily_limit(user_id, settings.private_daily_limit) - used, settings.max_per_message), 0)


def _daily_limit(user_id: int, limit: int) -> int:
    """他私聊人设的表现力档位收窄每日额度（低档更少），不会超过后台设的上限。"""

    if limit <= 0:
        return limit
    try:
        from ...affinity_perks import bonus_limit

        # 好感等级加成算在后台上限之内的“额外额度”，再按人设档位收窄
        limit = bonus_limit(limit, user_id, "private_sticker_bonus")
    except Exception:  # noqa: BLE001
        pass
    try:
        from .persona import sticker_scale

        scale = sticker_scale(user_id)
    except Exception:  # noqa: BLE001
        return limit
    return min(limit, max(1, round(limit * scale)))


def _note_sticker_sent(user_id: int, today: str, count: int) -> None:
    def change(record: dict[str, Any]) -> None:
        flags = record["flags"]
        if flags.get("sticker_day") != today:
            flags["sticker_day"] = today
            flags["sticker_used"] = 0
        flags["sticker_used"] = int(flags.get("sticker_used") or 0) + count
        flags["sticker_last"] = time.time()

    store.update(user_id, change)


def private_sticker_instruction(user_id: int, today: str, *, allow: bool = True) -> str:
    """本轮表情包菜单与用法；关了、额度用完、冷却中或库里没有通用表情时返回空串。"""

    if not allow or private_sticker_left(user_id, today) <= 0:
        return ""
    stickers = tuple(available_stickers(None))
    if not stickers:
        return ""
    settings = load_sticker_settings()
    # 轮换按人记（private_scope）：他刚收到过的那几张往后排。
    menu = menu_entries(
        private_scope(user_id), stickers, size=settings.menu_size, seed=str(user_id), settings=settings
    )
    tags = [
        (tag, count)
        for tag, count in tag_counts(PRIVATE_STICKER_SCOPE, stickers=stickers)
        if count >= 2
    ][:12]
    if not settings.menu_show_tags:
        tags = []
    return sticker_instruction(
        menu,
        tags,
        frequency=settings.frequency,
        max_per_message=settings.max_per_message,
    )


# ── 规划 ───────────────────────────────────────────────────────────────────


def _clean(text: str) -> str:
    return normalize_qq_text(text).text.strip()


def _tokens(part: str) -> list[tuple[str, str]]:
    """一条里的文字、表情包标记、媒体标记，按出现顺序。代码块原样当文字。"""

    if "```" in part:
        return [("text", part)]
    spans: list[tuple[int, int, str, str]] = []
    for match in _STICKER_RE.finditer(part):
        spans.append((match.start(), match.end(), "sticker", match.group(1).strip()))
    for match in _MEDIA_RE.finditer(part):
        spans.append(
            (match.start(), match.end(), _KIND[match.group(1).lower()], match.group(2))
        )
    spans.sort()
    tokens: list[tuple[str, str]] = []
    cursor = 0
    for start, end, kind, value in spans:
        if start < cursor:
            continue
        if start > cursor:
            tokens.append(("text", part[cursor:start]))
        tokens.append((kind, value))
        cursor = end
    if cursor < len(part):
        tokens.append(("text", part[cursor:]))
    return tokens


def _native_reply_tokens(
    text: str, *, artifacts: bool, stickers: bool = False
) -> list[tuple[str, str]]:
    # Code examples stay literal; QQ-only stickers never become native media.
    items: list[tuple[str, str]] = []

    def add(kind: str, value: str) -> None:
        if (kind == "sticker" and not stickers) or (
            kind in {"image", "file"} and not artifacts
        ):
            return
        if kind == "text" and items and items[-1][0] == "text":
            items[-1] = ("text", items[-1][1] + value)
        else:
            items.append((kind, value))

    def prose(value: str) -> None:
        for kind, token in _tokens(value):
            add(kind, token)

    start = 0
    for code in _CODE_LITERAL_RE.finditer(text):
        prose(text[start : code.start()])
        add("text", code[0])
        start = code.end()
    prose(text[start:])
    return items


def plan_private_reply(
    text: str,
    *,
    emotion: object = None,
    text_only: bool = False,
    native_artifacts: bool = False,
    native_stickers: bool = False,
) -> tuple[RhythmPlan, list[OutItem]]:
    """Use the same rhythm and marker parser; native artifacts require an explicit port."""
    plan: RhythmPlan | None = None
    if text_only:
        text = text.strip()
        leading = _RHYTHM_TAG_RE.match(text)
        body = "".join(
            value if kind == "text" else f"[{kind}:{value}]"
            for kind, value in _native_reply_tokens(
                text[leading.end() :] if leading else text,
                artifacts=native_artifacts,
                stickers=native_stickers,
            )
        ).strip()
        if _NATIVE_RICH_RE.search(body):
            declared = normalize_rhythm(leading[1]) if leading else RHYTHM_AUTO
            plan = single_rhythm(body, source="structured", declared=declared)
            if not (native_artifacts or native_stickers):
                return plan, [OutItem("text", body)]
        text = f"{leading[0]}{body}" if leading else body
    if plan is None:
        markup = parse_rhythm_markup(text)
        plan = plan_text_rhythm(
            markup.text,
            parts=markup.parts,
            declared=markup.rhythm,
            scene="private",
            settings=private_rhythm_settings(),
            emotion=emotion,
        )
    items: list[OutItem] = []
    for part, delay in zip(plan.parts, plan.delays, strict=False):
        first = True
        if text_only:
            tokens = (
                _native_reply_tokens(
                    part, artifacts=native_artifacts, stickers=native_stickers
                )
                if native_artifacts or native_stickers
                else [("text", part)]
            )
        else:
            tokens = _tokens(part)
        for kind, value in tokens:
            if kind == "text":
                cleaned = value.strip() if text_only else _clean(value)
                if not cleaned:
                    continue
                value = cleaned
            pause = delay if first else MEDIA_PAUSE_SECONDS
            items.append(OutItem(kind, value, pause if items else 0.0))
            first = False
    if len(items) > MAX_MESSAGES:
        # 先收拢说明文字，为产物保留发送位置；不能把文件静默截掉。
        texts = [item.value for item in items if item.kind == "text"]
        media = [item for item in items if item.kind != "text"]
        if len(media) + bool(texts) > MAX_MESSAGES:
            kept = media[: MAX_MESSAGES - 1]
            omitted = media[MAX_MESSAGES - 1 :]
            if text_only:
                texts.append(
                    f"（本次消息条数已到上限，还有 {len(omitted)} 个产物未发送。）"
                )
            else:
                texts.append(
                    f"（本次消息条数已到上限，还有 {len(omitted)} 个附件或表情未发送；"
                    "请让我分批发送剩余附件。）"
                )
            media = kept
        items = ([OutItem("text", "\n".join(texts))] if texts else []) + media
    return plan, items


def plain_text(text: str) -> str:
    """不发送时（例如历史转述）把标记换成可读占位。"""

    _plan, items = plan_private_reply(text)
    return "\n".join(_placeholder(item) for item in items)


def _placeholder(item: OutItem) -> str:
    if item.kind == "text":
        return item.value
    if item.kind == "sticker":
        return f"[表情包: {item.value}]"
    if item.kind == "image":
        return "[图片]"
    return f"[文件: {item.value.rsplit('/', 1)[-1]}]"


# ── 发送 ───────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class Delivery:
    delivered: list[str]
    stickers: int = 0
    images: int = 0
    files: int = 0
    dropped: int = 0
    # 分条发到一半他插话：后面没发的条数（文字/表情包）。没发的内容不在 delivered 里。
    interrupted: bool = False
    skipped: int = 0
    skipped_stickers: int = 0
    # 实际送达的文字条数与本次节奏（统计与 Trace 用）
    text_parts: int = 0
    rhythm: str = ""
    planned: int = 0
    delivery_unknown: bool = False
    authorization_lost: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.delivered)

    def confirm_text(self, parts: tuple[str, ...]) -> None:
        self.delivered.extend(parts)
        self.text_parts += len(parts)


@dataclass(frozen=True, slots=True)
class TextDeliveryReceipt:
    """一个计划片的真实回执。未完成或未知时停止，不能补发这一片。

    delivered 只列协议端确认的可读源文本，不是计划原文、HTML 或消息 ID。
    完整送达一个片时才设 complete=True，可明确返回已确认的部分前缀。
    """

    delivered: tuple[str, ...] = ()
    complete: bool = False
    delivery_unknown: bool = False


@dataclass(frozen=True, slots=True)
class NativeArtifactReceipt:
    status: Literal["confirmed", "not_sent", "authorization_lost", "unknown"]
    message_id: str | None = None
    notice: str | None = None


async def _native_delivery_item(
    result: Delivery,
    item: OutItem,
    send_text: Callable[[str], Awaitable[TextDeliveryReceipt]],
    send_artifact: Callable[[OutItem], Awaitable[NativeArtifactReceipt]] | None,
) -> bool:
    """Return True only if the next item may be attempted."""
    source = item.value
    try:
        if send_artifact is not None and item.kind in {"image", "file", "sticker"}:
            artifact = await send_artifact(item)
            if artifact.status == "confirmed" and artifact.message_id:
                result.delivered.append(_placeholder(item))
                if item.kind == "sticker":
                    result.stickers += 1
                elif item.kind == "image":
                    result.images += 1
                else:
                    result.files += 1
                return True
            if artifact.status == "authorization_lost":
                result.authorization_lost = True
                return False
            if artifact.status != "not_sent":
                result.delivery_unknown = True
                return False
            result.dropped += 1
            if item.kind == "sticker":
                return True
            source = artifact.notice or "（附件未发出：本轮没有可核实的对应产物。）"
        receipt = await send_text(source)
    except Exception:  # noqa: BLE001 - do not retry an uncertain native delivery
        result.delivery_unknown = True
        return False
    result.confirm_text(receipt.delivered)
    result.delivery_unknown = receipt.delivery_unknown
    return receipt.complete and not receipt.delivery_unknown


Sender = Any  # async (Message) -> None（事件回复）或 SendStatus（后台私聊）


async def _sticker_segment(
    user_id: int, name: str, budget: list[int], sent_ids: list[str] | None = None
) -> MessageSegment | None:
    if budget[0] <= 0:
        return None
    stickers = available_stickers(None)
    _how, candidates = match_stickers(name, None, stickers=stickers)
    if not candidates:
        # 模型写了库里没有的名字：记下来给管理员补图/设别名（不记是谁的私聊）。
        with contextlib.suppress(Exception):
            note_miss(name, None)
        return None
    # 同一次回复里不重复发同一张；轮换按人记。
    pool = [item for item in candidates if item.sticker_id not in (sent_ids or [])] or candidates
    picked = pick_sticker(private_scope(user_id), pool)
    if picked is None:
        return None
    try:
        data = sticker_path(picked).read_bytes()
    except Exception:  # noqa: BLE001
        return None
    budget[0] -= 1
    if sent_ids is not None:
        sent_ids.append(picked.sticker_id)
    image = MessageSegment.image(data)
    image.data["sub_type"] = 1
    image.data["summary"] = f"[{picked.name}]"
    return image


async def deliver(
    user_id: int,
    text: str,
    send: Sender = None,
    *,
    send_text: Callable[[str], Awaitable[TextDeliveryReceipt]] | None = None,
    send_artifact: Callable[[OutItem], Awaitable[NativeArtifactReceipt]] | None = None,
    send_sticker: Callable[[OutItem], Awaitable[NativeArtifactReceipt]] | None = None,
    upload_file: Any = None,
    today: str = "",
    sleep: Any = asyncio.sleep,
    interrupt: InterruptWatch | None = None,
    current: Callable[[], bool] | None = None,
    pipeline: str = "turn",
    speak: bool = False,
    emotion: object = None,
) -> Delivery:
    """规划并依次发送；某条发送失败就停（后面的不发），返回已送达的部分。

    ``interrupt`` 触发后（他发了新消息）剩下的文字/表情包不再发送，图片/文件按
    ``PRIVATE_AGENT_INTERRUPT_KEEP_MEDIA`` 决定是否照发；第一条永远会发。
    原生协议传 ``send_text`` 代替 ``send``：授权、分片、格式化、确认均由协议端负责；
    不访问 QQ 媒体、语音或按用户号统计的旧状态。未传原生产物回调时仍只发文字。
    """

    if (send is None) == (send_text is None) or (
        (send_artifact is not None or send_sticker is not None) and send_text is None
    ):
        msg = "请选择一个私聊发送器"
        raise ValueError(msg)
    plan, items = plan_private_reply(
        text,
        emotion=emotion,
        text_only=send_text is not None,
        native_artifacts=send_artifact is not None,
        native_stickers=send_sticker is not None,
    )
    result = Delivery([], rhythm=plan.rhythm, planned=len(items))
    if (
        send_text is None
        and speak
        and items
        and all(item.kind == "text" for item in items)
    ):
        from ..adapters.qq.outbound import send_private_record
        from ..runtime.deepseek_turn import synthesize
        from ..speech.receipt import DELIVERY_CONFIRMED_SUCCESS, DELIVERY_UNKNOWN

        body = "\n".join(item.value for item in items)
        if audio := await synthesize(body):
            if current is not None and not current():
                result.authorization_lost = True
                return result
            state = await send_private_record(send, audio)
            if state == DELIVERY_UNKNOWN:
                result.delivery_unknown = True
                return result
            if state == DELIVERY_CONFIRMED_SUCCESS:
                result.delivered.append(body)
                _after_delivery(user_id, result, pipeline)
                return result

    budget = [
        private_sticker_left(user_id, today) if send_text is None and today else 0
    ]
    picked_ids: list[str] = []
    delivered_ids: list[str] = []
    keep_media = send_text is None and keep_media_on_interrupt()
    for index, item in enumerate(items):
        if index and interrupt is not None and not result.interrupted:
            if await interrupt.pause(item.delay, sleep):
                result.interrupted = True
                if send_text is None:
                    dbg(
                        f"私聊用户 {user_id} 分条发到第 {len(result.delivered)} 条时发来新消息，"
                        "剩下的不发了"
                    )
            delay = 0.0
        else:
            delay = item.delay
        if result.interrupted and not (keep_media and item.kind in {"image", "file"}):
            result.skipped += 1
            if item.kind == "sticker":
                result.skipped_stickers += 1
            continue
        if result.interrupted:
            delay = min(delay, MEDIA_PAUSE_SECONDS)
        if send_text is not None:
            if delay:
                await sleep(delay)
            if not await _native_delivery_item(
                result,
                item,
                send_text,
                send_sticker if item.kind == "sticker" else send_artifact,
            ):
                break
            continue
        from .computer import read_for_send

        message: Message | None = None
        record = _placeholder(item)
        note: str | None = None
        if item.kind == "text":
            message = Message(MessageSegment.text(item.value))
        elif item.kind == "sticker":
            segment = await _sticker_segment(user_id, item.value, budget, picked_ids)
            if segment is None:
                result.dropped += 1
                continue
            message = Message(segment)
            record = f"[表情包: {item.value}]"
        elif item.kind == "image":
            try:
                data, kind, _name = await read_for_send(
                    user_id, item.value, max_bytes=MAX_IMAGE_BYTES
                )
                if kind != "image":
                    raise ValueError("不是图片")
                message = Message(MessageSegment.image(data))
            except Exception as exc:  # noqa: BLE001
                note = f"（图片没发出去：{_reason(exc)}）"
        else:
            try:
                data, _kind, name = await read_for_send(
                    user_id, item.value, max_bytes=MAX_FILE_BYTES
                )
                if upload_file is None:
                    raise RuntimeError("当前协议端不支持私聊传文件")
                if delay:
                    await sleep(delay)
                if current is not None and not current():
                    result.authorization_lost = True
                    break
                await upload_file(name, data)
                result.files += 1
                result.delivered.append(f"[文件: {name}]")
                continue
            except Exception as exc:  # noqa: BLE001
                note = f"（文件没发出去：{_reason(exc)}）"
        if note is not None:
            message = Message(MessageSegment.text(note))
            record = note
            result.dropped += 1
        if delay:
            await sleep(delay)
        if current is not None and not current():
            result.authorization_lost = True
            break
        try:
            state = await send(message)
            if state in ("delivery_unknown", "failed"):
                result.delivery_unknown = state == "delivery_unknown"
                result.skipped += len(items) - index
                break
        except Exception:  # noqa: BLE001
            dbg_exc(
                f"私聊用户 {user_id} 第 {len(result.delivered) + 1} 条发送失败，停止后续"
            )
            break
        if item.kind == "text":
            result.confirm_text((record,))
            continue
        result.delivered.append(record)
        if item.kind == "sticker":
            result.stickers += 1
            if picked_ids:
                delivered_ids.append(picked_ids[-1])
        elif item.kind == "image" and note is None:
            result.images += 1
    if result.stickers and today:
        try:
            _note_sticker_sent(user_id, today, result.stickers)
            # 库的使用次数和“这张刚发过”也记上（以前私聊发的不计数，统计里看不到）。
            note_private_sent(user_id, delivered_ids)
        except Exception:  # noqa: BLE001
            dbg_exc("私聊表情包计数失败(忽略)")
    if send_text is None:
        if result.dropped:
            dbg(f"私聊用户 {user_id} 回复里有 {result.dropped} 个媒体没发出去")
        _after_delivery(user_id, result, pipeline)
    return result


def _after_delivery(user_id: int, result: Delivery, pipeline: str) -> None:
    """记条数分布；被打断时记下“说到一半”（只记条数）并写 Trace。都不影响发送结果。"""

    try:
        note_delivery(
            user_id,
            parts=result.text_parts,
            rhythm=result.rhythm,
            media=result.stickers + result.images + result.files,
            interrupted=result.interrupted,
            skipped=result.skipped,
        )
        if result.interrupted and result.skipped:
            note_cut(
                user_id,
                sent_parts=len(result.delivered),
                unsent_parts=result.skipped - result.skipped_stickers,
                unsent_media=result.skipped_stickers,
                pipeline=pipeline,
            )
    except Exception:  # noqa: BLE001
        dbg_exc("私聊分条统计失败(忽略)")
    try:
        from ..runtime.execution_trace import trace_event

        trace_event(
            "decision",
            "私聊分条发送",
            status="success",
            output={
                "user_id": user_id,
                "pipeline": pipeline,
                "rhythm": result.rhythm,
                "planned": result.planned,
                "sent": len(result.delivered),
                "text_parts": result.text_parts,
                "interrupted": result.interrupted,
                "skipped": result.skipped,
            },
        )
    except Exception:  # noqa: BLE001
        dbg_exc("私聊分条 Trace 记录失败(忽略)")


def _reason(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:40]


def file_uploader(bot: Any, user_id: int) -> Any:
    """``upload_private_file``（NapCat/LLOneBot 支持），base64 交给协议端。"""

    async def upload(name: str, data: bytes) -> None:
        await bot.call_api(
            "upload_private_file",
            user_id=user_id,
            file="base64://" + base64.b64encode(data).decode("ascii"),
            name=name,
        )

    return upload


__all__ = [
    "Delivery",
    "NativeArtifactReceipt",
    "OutItem",
    "TextDeliveryReceipt",
    "deliver",
    "file_uploader",
    "plain_text",
    "plan_private_reply",
    "private_sticker_instruction",
    "private_sticker_left",
]
