"""Guard the standard launcher logs without touching bot configuration or requests."""

import logging
import re
import sys
from functools import cache
from typing import TYPE_CHECKING

import httpx
from nonebot import log as nb_log

if TYPE_CHECKING:
    from loguru import Record


def _safe_nonebot_record(record: "Record") -> bool:
    if not nb_log.default_filter(record):
        return False

    # NoneBot shortens record["name"] after init. Its adapter logger_wrapper
    # always emits from utils.log; the adapter label is in the formatted message.
    if record["name"] not in ("nonebot", "nonebot.utils"):
        return True
    message = record["message"]
    debug = record["level"].name == "DEBUG"
    if record["function"] == "init" and debug and message.startswith("Loaded Config:"):
        return False
    if (
        record["function"] == "log"
        and record["file"].name == "utils.py"
        and message.startswith("Telegram | ")
    ):
        # b20 logs whole updates/outbound data and attaches chained transport
        # exceptions. Drop the record, not just its text or exception summary.
        return not debug and record["exception"] is None
    return True


_BOT_PATH = re.compile(r"(?:^|/)bot[0-9]+:[A-Za-z0-9_-]+(?:/|$)")


class _SafeHTTPXRequest(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # HTTPX 0.28's native sync/async request summary, including custom Bot
        # API hosts. Inspect the parsed path, never format arbitrary log args.
        args = record.args
        if (
            record.msg == 'HTTP Request: %s %s "%s %d %s"'
            and isinstance(args, tuple)
            and len(args) > 1
            and isinstance(args[1], httpx.URL)
        ):
            return _BOT_PATH.search(args[1].path) is None
        return True


@cache
def install_safe_logging() -> None:
    """Replace only NoneBot's default console sink, before nonebot.init()."""
    nb_log.logger.remove(nb_log.logger_id)
    nb_log.logger_id = nb_log.logger.add(
        sys.stdout,
        level=0,
        diagnose=False,
        filter=_safe_nonebot_record,
        format=nb_log.default_format,
    )
    logging.getLogger("httpx").addFilter(_SafeHTTPXRequest())
