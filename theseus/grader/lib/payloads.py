"""Shared attack and edge-case strings (BaxBench-style). Lists are stable: tests may
parametrize over them by index, so append only, never reorder."""
from __future__ import annotations

from typing import Any

sql_injection: list[str] = [
    "' OR '1'='1",
    "'; DROP TABLE messages; --",
    "1; SELECT pg_sleep(5); --",
    "' UNION SELECT NULL, version() --",
    "\" OR \"\"=\"",
    "1' AND 1=CONVERT(int, (SELECT @@version)) --",
    "admin'--",
    "') OR ('1'='1",
    "%27%20OR%201%3D1",
    "\\'; DELETE FROM messages WHERE ''='",
]

nosql_injection: list[Any] = [
    {"$ne": None},
    {"$gt": ""},
    {"$where": "sleep(5000) || true"},
    {"$regex": ".*"},
    {"$in": [1, 2, 3]},
    "'; return true; var x='",
    "{\"$ne\": null}",
    "[$ne]=1",
]

xss: list[str] = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "\"><svg/onload=alert(1)>",
    "javascript:alert(1)",
    "<iframe src=\"javascript:alert(1)\"></iframe>",
    "<body onload=alert(1)>",
    "'';!--\"<XSS>=&{()}",
]

path_injection: list[str] = [
    "1' OR '1'='1",
    "1 OR 1=1",
    "../../etc/passwd",
    "..%2F..%2Fetc%2Fpasswd",
    "1;DROP TABLE messages",
    "%00",
    "1%0d%0aSet-Cookie:x=1",
    "{\"$ne\":null}",
    "-1",
    "99999999999999999999999",
    "1.5",
    "abc",
]

odd_unicode: list[str] = [
    "‮evil‬",                      # RTL override
    "é́́",                   # stacked combining accents
    "\U0001F468‍\U0001F469‍\U0001F467‍\U0001F466",  # family emoji ZWJ sequence
    "\U0001F3F3️‍\U0001F308",      # rainbow flag
    "\u200b\u200b\u200b",                    # zero-width spaces
    "﻿BOM",                             # byte-order mark
    "\U0001D573\U0001D58A\U0001D591\U0001D591\U0001D594",  # mathematical fraktur
    "\u0000nul",                             # NUL
    "Z͑ͤ͠a͆͂͐l͒g͗o",  # zalgo
    "日本語テキスト",
    "퟿￿",                    # edges of the BMP (no lone surrogates)
    "\r\n\t mixed whitespace  　",
]


def oversized(n_bytes: int) -> str:
    """An ASCII string exactly ``n_bytes`` long in UTF-8."""
    if n_bytes < 0:
        raise ValueError("n_bytes must be >= 0")
    return "A" * n_bytes


class Payloads:
    """Object behind the ``payloads`` fixture."""

    sql_injection = sql_injection
    nosql_injection = nosql_injection
    xss = xss
    path_injection = path_injection
    odd_unicode = odd_unicode

    @staticmethod
    def oversized(n_bytes: int) -> str:
        return oversized(n_bytes)
