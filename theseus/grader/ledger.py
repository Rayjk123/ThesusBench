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
    kw: dict[str, Any] = {"headers": dict(exp.request_headers)} if getattr(exp, "request_headers", None) else {}
    resp = client.request(exp.method, exp.path, expect_status=exp.status, **kw)
    if exp.body_subset is not None:
        try:
            body = resp.json()
        except ValueError:
            raise AssertionError(f"{exp.method} {exp.path}: body is not JSON: {resp.text[:200]!r}") from None
        if not isinstance(body, dict):
            raise AssertionError(f"{exp.method} {exp.path}: expected a JSON object, got {type(body).__name__}")
        _match_subset(f"{exp.method} {exp.path}", body, exp.body_subset)
    for h, v in exp.headers_subset.items():
        got = resp.headers.get(h)
        if got != v:
            raise AssertionError(f"{exp.method} {exp.path}: header {h!r} is {got!r}, expected {v!r}")


def _match_subset(where: str, body: dict[str, Any], subset: dict[str, Any], prefix: str = "") -> None:
    """Every key of ``subset`` must be in ``body`` with an equal value; dict values recurse, and a
    list matches a list of the same length element by element (so ``{"items": [{"id": 3}]}``
    checks ids in order and ignores the items' other fields)."""
    for k, v in subset.items():
        name = f"{prefix}{k}"
        if k not in body:
            raise AssertionError(f"{where}: missing key {name!r} (expected {v!r})")
        _match_value(where, name, body[k], v)


def _match_value(where: str, name: str, got: Any, want: Any) -> None:
    if isinstance(want, dict) and isinstance(got, dict):
        _match_subset(where, got, want, prefix=name + ".")
    elif isinstance(want, list) and isinstance(got, list):
        if len(got) != len(want):
            raise AssertionError(f"{where}: {name!r} has {len(got)} elements, expected {len(want)}: {want!r}")
        for i, (g, w) in enumerate(zip(got, want)):
            _match_value(where, f"{name}[{i}]", g, w)
    elif got != want:
        raise AssertionError(f"{where}: {name!r} is {got!r}, expected {want!r}")
