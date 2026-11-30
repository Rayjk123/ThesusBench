"""Strict RFC 3339 timestamps as the clock service and apps emit them:
``YYYY-MM-DDTHH:MM:SS.mmmZ`` (UTC, exactly three fraction digits, literal Z)."""
from __future__ import annotations

import re
from datetime import datetime, timezone

_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{3})Z$")


def parse(s: str) -> datetime:
    if not isinstance(s, str):
        raise AssertionError(f"timestamp must be a string, got {type(s).__name__}: {s!r}")
    m = _RE.match(s)
    if not m:
        raise AssertionError(f"not a strict RFC 3339 UTC timestamp with ms and Z: {s!r}")
    y, mo, d, h, mi, sec, ms = (int(g) for g in m.groups())
    try:
        return datetime(y, mo, d, h, mi, sec, ms * 1000, tzinfo=timezone.utc)
    except ValueError as e:
        raise AssertionError(f"invalid timestamp {s!r}: {e}") from None


def format(dt: datetime) -> str:  # noqa: A001 - mirrors parse
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
