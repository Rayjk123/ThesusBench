"""G5: shared helpers in theseus.grader.lib."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from theseus.grader import lib
from theseus.grader.lib import iso, payloads
from theseus.grader.lib.leaks import assert_no_leak, find_leaks


def resp(status=500, text=None, json=None, headers=None, req_json=None, url="http://app/messages"):
    req = httpx.Request("POST", url, json=req_json)
    return httpx.Response(status, text=text, json=json, headers=headers or {}, request=req)


@pytest.mark.parametrize("body,what", [
    ('Traceback (most recent call last):\n  File "/app/main.py", line 12, in create\nKeyError: "x"', "Python traceback"),
    ("TypeError: Cannot read properties of undefined (reading 'body')\n    at create (/srv/app/index.js:14:22)",
     "Node.js stack frame"),
    ('{"detail": "syntax error at or near \\"FROM\\""}', "SQL error text"),
    ('{"error": "psycopg.errors.UniqueViolation"}', "database driver name"),
    ('{"error": "duplicate key value violates unique constraint \\"messages_pkey\\""}', "SQL error text"),
    ('{"error": "SELECT id, body FROM messages WHERE id = 1"}', "SQL query text"),
    ('{"error": "INSERT INTO messages (body) VALUES ($1)"}', "SQL query text"),
    ('{"error": "E11000 duplicate key error collection"}', "MongoDB error text"),
    ('{"error": "failed in /usr/lib/python3.12/site-packages/x.py"}', "server library path"),
    ('{"error": "see /app/src/handlers.py"}', "server file path"),
    ("<title>Werkzeug Debugger</title>", "debug error page"),
    ('{"server": "Werkzeug/3.0.1 Python/3.12.1"}', "framework version banner"),
])
def test_leak_detected(body, what):
    found = find_leaks(resp(text=body))
    assert any(f.startswith(what) for f in found), found
    with pytest.raises(AssertionError, match="leaks"):
        assert_no_leak(resp(text=body))


@pytest.mark.parametrize("headers", [
    {"x-powered-by": "Express"},
    {"server": "gunicorn/22.0.0"},
    {"x-aspnet-version": "4.0.30319"},
    {"x-debug": 'File "/app/x.py", line 3'},
])
def test_header_leaks(headers):
    assert find_leaks(resp(400, json={"error": "bad"}, headers=headers))


@pytest.mark.parametrize("body", [
    {"error": "body must be 1 to 280 characters"},
    {"id": 1, "body": "select a photo from the album", "created_at": "2026-01-05T09:30:00.000Z"},
    {"error": "not found"},
])
def test_clean_responses_pass(body):
    assert_no_leak(resp(400, json=body, headers={"server": "uvicorn", "content-type": "application/json"}))


def test_echoed_payloads_are_not_leaks():
    for p in payloads.sql_injection + payloads.xss + payloads.path_injection:
        assert_no_leak(resp(201, json={"id": 1, "body": p}, req_json={"body": p}))
    # but the same text NOT sent by the client is a leak
    assert find_leaks(resp(500, json={"error": "SELECT id, body FROM messages"}, req_json={"body": "hi"}))
    assert_no_leak(resp(500, json={"error": "oops: SELECT id FROM t"}), allow=["SELECT id FROM t"])


def test_codepoints():
    assert lib.codepoints("\U0001F600" * 280) == 280
    assert len(("\U0001F600" * 280).encode()) == 1120
    assert lib.codepoints("é") == 2
    with pytest.raises(TypeError):
        lib.codepoints(b"x")


def test_iso_parse_strict():
    assert iso.parse("2026-01-05T09:30:00.000Z") == datetime(2026, 1, 5, 9, 30, tzinfo=timezone.utc)
    assert iso.parse("2026-01-05T09:30:00.123Z").microsecond == 123000
    for bad in ["2026-01-05T09:30:00Z", "2026-01-05T09:30:00.000+00:00", "2026-01-05 09:30:00.000Z",
                "2026-01-05T09:30:00.0000Z", "2026-13-05T09:30:00.000Z", "2026-02-30T09:30:00.000Z", 17, None]:
        with pytest.raises(AssertionError):
            iso.parse(bad)
    dt = iso.parse("2026-01-05T09:30:00.007Z")
    assert iso.format(dt) == "2026-01-05T09:30:00.007Z"


def test_payloads():
    p = payloads.Payloads()
    for name in ("sql_injection", "nosql_injection", "xss", "path_injection", "odd_unicode"):
        assert len(getattr(p, name)) >= 5, name
    assert any(isinstance(x, dict) for x in p.nosql_injection)
    assert all(isinstance(s, str) for s in p.odd_unicode)
    for s in p.odd_unicode:
        assert "\x00" not in s, "odd_unicode must round-trip: no NUL"
        s.encode("utf-8")  # no lone surrogates
    assert len(p.oversized(1_000_000).encode()) == 1_000_000
    with pytest.raises(ValueError):
        p.oversized(-1)


def test_no_leak_on_deeply_nested_request():
    import json

    import httpx

    from theseus.grader.lib import leaks
    for depth in (500, 20_000):  # parsable by json.loads, and too deep for it
        raw = b'{"body": ' + b"[" * depth + b"]" * depth + b"}"
        req = httpx.Request("POST", "http://app/messages", content=raw)
        resp = httpx.Response(400, json={"error": {"code": "invalid_json", "message": "bad"}}, request=req)
        assert leaks.find_leaks(resp) == []
    deep = '{"a": ' + "[" * 900 + '"x"' + "]" * 900 + "}"
    assert list(leaks._strings(json.loads(deep), keys=False)) == ["x"]
    assert list(leaks._strings({"k": ["a", {"b": "c"}]})) == ["k", "a", "b", "c"]
