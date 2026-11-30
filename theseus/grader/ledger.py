"""Persistence ledger: JSON lines in the run directory, plus the generated checks
that make up the ``persistence`` suite.

Where the ledger lives (contract leaves this open; see notes/grader.md):
``--theseus-ledger`` > ``$THESEUS_LEDGER`` > ``<dir of endpoints.json>/ledger.jsonl``.
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from theseus.grader.interfaces import Expect

ENV_VAR = "THESEUS_LEDGER"


def ledger_path(explicit: str | None, endpoints: Path | None) -> Path | None:
    p = explicit or os.environ.get(ENV_VAR)
    if p:
        return Path(p)
    if endpoints is not None:
        return Path(endpoints).resolve().parent / "ledger.jsonl"
    return None


class FileLedger:
    """Ledger implementation. Safe for concurrent writers (flock per append)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, sort_keys=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.write(line + "\n")
                f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def records(self, kind: str | None = None) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        with open(self.path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError as e:
                    raise ValueError(f"{self.path}:{n}: bad ledger line: {e}") from None
                if kind is None or rec.get("kind") == kind:
                    out.append(rec)
        return out


def load_expect(path: Path) -> Callable[[dict[str, Any]], Expect | None]:
    spec = importlib.util.spec_from_file_location(f"theseus_expect_{abs(hash(str(path)))}", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = getattr(mod, "expect", None)
    if not callable(fn):
        raise pytest.UsageError(f"{path}: must define expect(record) -> Expect")
    return fn


def record_key(rec: dict[str, Any], index: int) -> str:
    key = rec.get("key")
    if key is None:
        key = f"{rec.get('kind', 'record')}-{index:06d}"
    return str(key).replace("[", "(").replace("]", ")")


def check_expect(client: Any, exp: Expect) -> None:
    """Run one Expect against the stack through a ContractClient."""
    if not isinstance(exp, Expect):
        raise TypeError(f"expect() must return Expect or None, got {type(exp).__name__}")
    resp = client.request(exp.method, exp.path, expect_status=exp.status)
    if exp.body_subset is not None:
        try:
            body = resp.json()
        except ValueError:
            raise AssertionError(f"{exp.method} {exp.path}: body is not JSON: {resp.text[:200]!r}") from None
        if not isinstance(body, dict):
            raise AssertionError(f"{exp.method} {exp.path}: expected a JSON object, got {type(body).__name__}")
        for k, v in exp.body_subset.items():
            if k not in body:
                raise AssertionError(f"{exp.method} {exp.path}: missing key {k!r} (expected {v!r})")
            if body[k] != v:
                raise AssertionError(f"{exp.method} {exp.path}: {k!r} is {body[k]!r}, expected {v!r}")
    for h, v in exp.headers_subset.items():
        got = resp.headers.get(h)
        if got != v:
            raise AssertionError(f"{exp.method} {exp.path}: header {h!r} is {got!r}, expected {v!r}")
