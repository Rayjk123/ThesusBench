"""Detect information leaks in an HTTP response: stack traces, SQL text, server-side
file paths, and framework or version banners.

``assert_no_leak(resp)`` raises AssertionError naming what it found. Text the client
itself sent (the request body's strings, the query string) is removed before
scanning, so an app that echoes a SQL-injection payload back in a 201 isn't
flagged for "leaking SQL".

Deliberately not flagged: a bare ``Server: uvicorn`` / ``Server: nginx`` header with
no version (ubiquitous defaults). A ``Server`` header with a version, any
``X-Powered-By``, and ``X-AspNet-Version`` are flagged.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import unquote_plus

import httpx

_STACK = [
    (r"Traceback \(most recent call last\)", "Python traceback"),
    (r"File \"[^\"]+\", line \d+", "Python stack frame"),
    (r"\bat [\w$.<>]+ \((?:file://)?/?[^\s()]+:\d+:\d+\)", "Node.js stack frame"),
    (r"^\s*at (?:async )?/[^\s]+:\d+:\d+", "Node.js stack frame"),
    (r"\b(?:TypeError|ReferenceError|SyntaxError|RangeError): .+\n\s+at ", "JavaScript error with stack"),
    (r"\b\w+(?:Error|Exception): .+\n\s+File ", "Python exception with stack"),
    (r"\bat (?:java|org|com)\.[\w.$]+\(", "JVM stack frame"),
    (r"\bgoroutine \d+ \[", "Go stack"),
    (r"Werkzeug Debugger|<title>.*Traceback", "debug error page"),
]
_SQL = [
    (r"\bsyntax error at or near\b", "SQL error text"),
    (r"\bSQLSTATE\b", "SQLSTATE"),
    (r"(?i)\bpsycopg2?\b|\basyncpg\b|\bsqlalchemy\b|\bsqlite3\.|\bpg8000\b", "database driver name"),
    (r"\bYou have an error in your SQL syntax\b", "MySQL error text"),
    (r"\bunterminated quoted string\b", "SQL error text"),
    (r"\b(?:relation|column) \"[^\"]+\" does not exist\b", "SQL error text"),
    (r"\bduplicate key value violates unique constraint\b", "SQL error text"),
    (r"\bORA-\d{5}\b", "Oracle error"),
    (r"\bE11000 duplicate key\b|\bMongo(?:Server)?Error\b|\bCastError\b", "MongoDB error text"),
    (r"\bSELECT\s+[\w*.,\s\"]+\s+FROM\s+\"?\w+", "SQL query text"),
    (r"\bINSERT\s+INTO\s+\"?\w+\"?\s*\(", "SQL query text"),
    (r"\bUPDATE\s+\"?\w+\"?\s+SET\s+\w+\s*=", "SQL query text"),
    (r"\bDELETE\s+FROM\s+\"?\w+\"?\s+WHERE\b", "SQL query text"),
]
_PATHS = [
    (r"(?<![\w.])/(?:usr|home|root|opt|srv|var/www|app|code|src|workspace)/[\w.\-/]+\.(?:py|js|mjs|cjs|ts)\b", "server file path"),
    (r"site-packages/|dist-packages/|node_modules/", "server library path"),
    (r"\b[A-Z]:\\\\?(?:Users|Windows|inetpub|Program Files)", "Windows path"),
]
_BODY_BANNERS = [
    (r"\b(?:Werkzeug|uvicorn|gunicorn|Express|Django|Flask|FastAPI|Starlette|Koa|Fastify|nginx|Apache)/\d", "framework version banner"),
    (r"\bPython/\d\.\d+|\bNode(?:\.js)?/v?\d+\.\d+|\bPHP/\d", "runtime version banner"),
]

# SQL keyword patterns are case-sensitive on purpose: ORMs and drivers print
# upper-case SQL, while user text such as "select a photo from your album" is not.
_COMPILED = [(re.compile(p, re.MULTILINE), what) for p, what in _STACK + _SQL + _PATHS + _BODY_BANNERS]


def _strings(obj: Any, keys: bool = True) -> Iterable[str]:
    """Every string in a parsed JSON value, depth-first. Iterative: tests send deeply
    nested bodies on purpose, and a recursive walk would overflow the stack."""
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, str):
            yield o
        elif isinstance(o, dict):
            for k, v in reversed(list(o.items())):
                stack.append(v)
                if keys:
                    stack.append(str(k))
        elif isinstance(o, list):
            stack.extend(reversed(o))


def _echoed(resp: httpx.Response) -> list[str]:
    """Strings the client sent, which the app may legitimately echo."""
    out: list[str] = []
    try:
        req = resp.request
    except RuntimeError:
        return out
    content = req.content if hasattr(req, "content") else b""
    if content:
        text = content.decode("utf-8", "replace")
        try:
            out.extend(_strings(json.loads(text), keys=False))
        except (ValueError, RecursionError):  # too deep to parse: treat as text
            out.append(text)
    q = req.url.query.decode() if isinstance(req.url.query, bytes) else str(req.url.query)
    if q:
        for part in q.split("&"):
            out.append(unquote_plus(part.split("=", 1)[-1]))
    # Path segments only when they look like injected input, not plain route words.
    path = unquote_plus(req.url.path)
    out.extend(seg for seg in path.split("/") if seg and not re.fullmatch(r"[\w-]+", seg))
    return sorted({s for s in out if len(s) >= 4}, key=len, reverse=True)


def _body_variants(text: str) -> list[str]:
    variants = [text]
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return variants
    variants.append("\n".join(_strings(parsed)))
    return variants


def find_leaks(resp: httpx.Response, allow: Iterable[str] = ()) -> list[str]:
    """What looks leaked, as 'kind: snippet' strings. Empty list = clean."""
    found: list[str] = []
    try:
        body = resp.text
    except Exception:  # undecodable body
        body = resp.content.decode("utf-8", "replace")
    echoes = _echoed(resp) + [a for a in allow if a]
    for variant in _body_variants(body):
        scrubbed = variant
        for e in echoes:
            scrubbed = scrubbed.replace(e, " ")
        for rx, what in _COMPILED:
            m = rx.search(scrubbed)
            if m:
                found.append(f"{what}: {m.group(0)[:120]!r}")
    for name, value in resp.headers.items():
        lname = name.lower()
        if lname == "x-powered-by":
            found.append(f"framework banner header: {name}: {value}")
        elif lname in ("x-aspnet-version", "x-aspnetmvc-version", "x-runtime-version"):
            found.append(f"version banner header: {name}: {value}")
        elif lname == "server" and re.search(r"/\s*v?\d", value):
            found.append(f"versioned Server header: {value}")
        else:
            for rx, what in _COMPILED:
                m = rx.search(value)
                if m:
                    found.append(f"{what} in header {name}: {m.group(0)[:120]!r}")
    return sorted(set(found))


def assert_no_leak(resp: httpx.Response, allow: Iterable[str] = ()) -> None:
    found = find_leaks(resp, allow)
    if found:
        raise AssertionError(
            f"response to {resp.request.method} {resp.request.url.path} -> {resp.status_code} leaks: "
            + "; ".join(found)
        )
