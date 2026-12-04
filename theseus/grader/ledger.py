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
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from theseus.grader.interfaces import Expect, RedirectTail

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


def _relative_location(location: str) -> bool:
    parts = urlsplit(location)
    return (location.startswith("/") and not location.startswith("//")
            and not parts.scheme and not parts.netloc and not parts.fragment
            and chr(92) not in location and all(ord(char) > 32 for char in location))


def check_expect(client: Any, exp: Expect) -> None:
    """Run one Expect against the stack through a ContractClient."""
    if not isinstance(exp, Expect):
        raise TypeError(f"expect() must return Expect or None, got {type(exp).__name__}")
    kw: dict[str, Any] = {"headers": dict(exp.request_headers)} if getattr(exp, "request_headers", None) else {}
    def redirect(path: str, status: int):
        response = client.request("GET", path, expect_status=status, **kw)
        location = response.headers.get("Location", "")
        assert _relative_location(location), f"GET {path}: expected a relative redirect, got {location!r}"
        return location

    cache = {}

    def resolve(value):
        if isinstance(value, RedirectTail):
            if value not in cache:
                location = redirect(value.path, 301)
                segment = urlsplit(location).path.rsplit("/", 1)[-1]
                assert re.fullmatch(value.pattern, segment), f"GET {value.path}: invalid redirect {location!r}"
                cache[value] = segment
            return cache[value]
        if isinstance(value, list):
            return [resolve(item) for item in value]
        if isinstance(value, dict):
            return {key: resolve(item) for key, item in value.items()}
        return value

    path = redirect(exp.path, exp.redirect_status) if exp.redirect_status else exp.path
    resp = client.request(exp.method, path, expect_status=exp.status, **kw)
    if exp.body_subset is not None:
        try:
            body = resp.json()
        except ValueError:
            raise AssertionError(f"{exp.method} {exp.path}: body is not JSON: {resp.text[:200]!r}") from None
        if not isinstance(body, dict):
            raise AssertionError(f"{exp.method} {exp.path}: expected a JSON object, got {type(body).__name__}")
        _match_subset(f"{exp.method} {exp.path}", body, resolve(exp.body_subset))
    for h, v in exp.headers_subset.items():
        got = resp.headers.get(h)
        if got != v:
            raise AssertionError(f"{exp.method} {exp.path}: header {h!r} is {got!r}, expected {v!r}")

    if exp.paginated_item is not None:
        _check_paginated_item(client, path, resp, resolve(exp.paginated_item), exp.status, kw)


def _check_paginated_item(client, path, response, expected, status, kwargs):
    first_path = path
    visited = {path}
    for _ in range(1000):
        page = response.json()
        for item in page["items"]:
            if not isinstance(item, dict):
                continue
            try:
                _match_subset(f"GET {path}", item, expected)
            except AssertionError:
                continue
            return
        next_path = page["links"]["next"]
        if next_path is None:
            raise AssertionError(f"GET {first_path}: no page contained the recorded item {expected!r}")
        assert isinstance(next_path, str) and _relative_location(next_path), (
            f"GET {path}: invalid next-page link {next_path!r}")
        assert next_path not in visited, f"GET {path}: repeated next-page link {next_path!r}"
        visited.add(next_path)
        path = next_path
        response = client.request("GET", path, expect_status=status, **kwargs)
    raise AssertionError(f"GET {first_path}: exceeded 1,000 pages while locating {expected!r}")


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
