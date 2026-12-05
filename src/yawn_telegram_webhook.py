"""Pure preflight for single-bot webhook mode; never contact the configured host."""

import re

_ORIGIN = re.compile(r"https://([A-Za-z0-9.-]+)(?::443)?/?")
_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_MAX_DNS_NAME_LENGTH = 253
_MIN_DNS_LABELS = 2
_LOCAL_SUFFIXES = {
    "localhost",
    "localdomain",
    "local",
    "internal",
    "lan",
    "home",
    "corp",
    "arpa",
    "invalid",
    "test",
    "example",
}


def webhook_origin(value: object) -> str | None:
    """Accept a DNS HTTPS origin on port 443, not an arbitrary URL or an IP literal."""
    if not isinstance(value, str) or not (match := _ORIGIN.fullmatch(value)):
        return None
    host = match[1].lower()
    labels = host.split(".")
    if (
        len(host) > _MAX_DNS_NAME_LENGTH
        or len(labels) < _MIN_DNS_LABELS
        or not all(_DNS_LABEL.fullmatch(label) for label in labels)
        or not re.fullmatch(r"[a-z]{2,63}", labels[-1])
        or labels[-1] in _LOCAL_SUFFIXES
    ):
        return None
    return f"https://{host}"
