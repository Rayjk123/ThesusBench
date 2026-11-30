"""Shared helpers pack tests may import (see theseus/grader/interfaces.py)."""
from __future__ import annotations

from theseus.grader.lib import iso, leaks, payloads  # noqa: F401


def codepoints(s: str) -> int:
    """Length in Unicode code points (what "280 characters" means in the tickets).

    Python strings are sequences of code points, so this is len(s); it exists so
    tests state the unit explicitly rather than reach for len(s.encode()).
    """
    if not isinstance(s, str):
        raise TypeError(f"codepoints() expects str, got {type(s).__name__}")
    return len(s)


__all__ = ["codepoints", "iso", "leaks", "payloads"]
