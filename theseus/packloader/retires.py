"""Globs over test IDs, for retires.yaml.

Only ``*`` (any run of characters, including dots) and ``?`` (one character) are
special. Everything else, including ``[`` and ``]`` from parametrized IDs such as
``01.security.sqli_body[drop_table]``, matches literally. (fnmatch would treat
brackets as character classes.)
"""
from __future__ import annotations

import re
from functools import lru_cache


@lru_cache(maxsize=1024)
def compile_glob(pattern: str) -> re.Pattern[str]:
    out = []
    for ch in pattern:
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def glob_match(pattern: str, test_id: str) -> bool:
    return compile_glob(pattern).match(test_id) is not None
