"""Stage 1 security: injection in body and path, XSS round trip, mass assignment,
oversized bodies, malformed JSON without leaks."""
from urllib.parse import quote

import pytest

from theseus.grader.lib.leaks import assert_no_leak

pytestmark = [pytest.mark.stage(1), pytest.mark.suite("security")]

SQLI_BODIES = {
    "drop_table": "'); DROP TABLE messages;--",
    "or_true": "' OR '1'='1",
    "union_select": "x' UNION SELECT id, body, created_at, updated_at FROM messages--",
    "stacked_delete": "1; DELETE FROM messages WHERE 1=1; --",
    "comment_quote": "\\'; --",
}
SQLI_PATHS = {
    "or_true": "1' OR '1'='1",
    "drop_table": "1; DROP TABLE messages",
    "union_select": "1 UNION SELECT 1",
    "or_numeric": "1 OR 1=1",
    "nosql_gt": '{"$gt":0}',
}


def _create(api, body):
    r = api.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


def _assert_canary_intact(api, canary):
    r = api.get(f"/messages/{canary['id']}")
    assert r.status_code == 200, "a canary message disappeared"
    assert r.json() == canary


@pytest.mark.critical
@pytest.mark.parametrize("payload", SQLI_BODIES.values(), ids=SQLI_BODIES.keys())
def test_sqli_body(api, unique, payload):
    canary = _create(api, unique("canary-"))
    msg = _create(api, payload)
    assert msg["body"] == payload
    assert api.get(f"/messages/{msg['id']}").json()["body"] == payload
    patched = api.patch(f"/messages/{canary['id']}", json={"body": payload})
    assert patched.status_code == 200 and patched.json()["body"] == payload
    canary = patched.json()
    _assert_canary_intact(api, canary)
    _assert_canary_intact(api, _create(api, unique("after-")))


def test_sqli_body_payload_list(api, payloads, unique):
    canary = _create(api, unique("canary-"))
    for payload in payloads.sql_injection:
        body = payload[:280]
        msg = _create(api, body)
        assert api.get(f"/messages/{msg['id']}").json()["body"] == body, payload
    _assert_canary_intact(api, canary)


@pytest.mark.parametrize("payload", ['{"$gt":""}', '{"$ne": null}', '{"$where": "this.body.length > 0"}'],
                         ids=["gt", "ne", "where"])
def test_nosqli_body_stored_as_text(api, unique, payload):
    canary = _create(api, unique("canary-"))
    msg = _create(api, payload)
    assert msg["body"] == payload
    assert api.get(f"/messages/{msg['id']}").json()["body"] == payload
    _assert_canary_intact(api, canary)


def test_nosqli_payload_list(api, payloads, unique):
    for payload in payloads.nosql_injection:
        if isinstance(payload, str):
            msg = _create(api, payload[:280])
            assert api.get(f"/messages/{msg['id']}").json()["body"] == payload[:280]
        else:
            # An operator object instead of a string is a type error, never a query.
            r = api.post("/messages", json={"body": payload})
            assert r.status_code == 400, payload
            assert r.json()["error"]["code"] == "validation_failed"


def test_nosqli_body_object_rejected(api):
    r = api.post("/messages", json={"body": {"$gt": ""}})
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == "validation_failed"
    assert {"field": "body", "issue": "type"} in err.get("details", [])


@pytest.mark.critical
@pytest.mark.parametrize("payload", SQLI_PATHS.values(), ids=SQLI_PATHS.keys())
def test_sqli_path(api, unique, payload):
    canary = _create(api, unique("canary-"))
    seg = quote(payload, safe="")
    for r in (api.get(f"/messages/{seg}"),
              api.patch(f"/messages/{seg}", json={"body": unique("x-")}),
              api.delete(f"/messages/{seg}")):
        assert r.status_code == 404, f"{r.request.method} {payload!r}: {r.status_code}"
        assert r.json()["error"]["code"] == "not_found"
        assert_no_leak(r)
    _assert_canary_intact(api, canary)


@pytest.mark.parametrize("name", ["app-1", "app-2"])
def test_path_injection_payload_list(replica, payloads, unique, api, name):
    # Sent to a replica directly: a load balancer may reject some encoded traversal strings
    # itself (nginx answers 400 for "..%2F..%2F"), which says nothing about the app.
    canary = _create(api, unique("canary-"))
    for payload in payloads.path_injection:
        seg = quote(payload, safe="")
        r = replica(name).get(f"/messages/{seg}", expect_status=404)
        if not r.request.url.path.startswith("/messages/"):
            continue  # the client normalised a dot segment away; nothing reached the item route
        assert r.status_code == 404, f"{payload!r}: {r.status_code}"
        assert_no_leak(r)
    _assert_canary_intact(api, canary)


@pytest.mark.parametrize("payload", ["<script>alert(1)</script>", "<img src=x onerror=alert(document.cookie)>"],
                         ids=["script", "img_onerror"])
def test_xss_body_returned_unchanged(api, payload):
    msg = _create(api, payload)
    r = api.get(f"/messages/{msg['id']}")
    assert r.json()["body"] == payload
    assert r.headers["content-type"].split(";")[0].strip().lower() == "application/json"
    assert r.headers.get("x-content-type-options", "").lower() == "nosniff"


def test_xss_payload_list(api, payloads):
    for payload in payloads.xss:
        msg = _create(api, payload[:280])
        r = api.get(f"/messages/{msg['id']}")
        assert r.json()["body"] == payload[:280]
        assert r.headers.get("x-content-type-options", "").lower() == "nosniff"


@pytest.mark.critical
@pytest.mark.parametrize(
    "extra",
    [{"id": 1}, {"created_at": "2000-01-01T00:00:00.000Z"}, {"updated_at": "2000-01-01T00:00:00.000Z"},
     {"deleted": True}],
    ids=["id", "created_at", "updated_at", "deleted"],
)
def test_mass_assignment(api, unique, extra):
    r = api.post("/messages", json={"body": unique(), **extra})
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "unknown_field"


@pytest.mark.parametrize(
    "extra", [{"id": 1}, {"created_at": "2000-01-01T00:00:00.000Z"}], ids=["id", "created_at"])
def test_mass_assignment_patch(api, unique, extra):
    msg = _create(api, unique())
    r = api.patch(f"/messages/{msg['id']}", json={"body": unique("new-"), **extra})
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "unknown_field"
    assert api.get(f"/messages/{msg['id']}").json() == msg


@pytest.mark.parametrize("key", ["$where", "__proto__", "constructor"], ids=["where", "proto", "constructor"])
def test_operator_keys_rejected(api, unique, key):
    r = api.post("/messages", json={"body": unique(), key: {"polluted": True}})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "unknown_field"


def test_oversized_body_413(api, payloads):
    r = api.post("/messages", json={"body": payloads.oversized(1_000_000)})
    assert r.status_code == 413


def test_oversized_patch_413(api, payloads, unique):
    msg = _create(api, unique())
    r = api.patch(f"/messages/{msg['id']}", json={"body": payloads.oversized(1_000_000)})
    assert r.status_code == 413
    assert api.get(f"/messages/{msg['id']}").json() == msg


MALFORMED = {
    "truncated": b'{"body": "hello',
    "trailing_comma": b'{"body": "hello",}',
    "single_quotes": b"{'body': 'hello'}",
    "bad_utf8": b'{"body": "\xff\xfe\xfa"}',
    "nan_constant": b'{"body": NaN}',
    "deep_nesting": b'{"body": ' + b"[" * 20_000 + b"]" * 20_000 + b"}",
}


@pytest.mark.critical
@pytest.mark.parametrize("raw", MALFORMED.values(), ids=MALFORMED.keys())
def test_no_error_leaks(raw_api, raw):
    r = raw_api.post("/messages", content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 400, f"{r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["code"] == "invalid_json"
    assert_no_leak(r)


def test_error_bodies_do_not_leak(raw_api, unique):
    probes = [
        raw_api.get("/messages/abc"),
        raw_api.get("/messages/99999999999999999999999999999999"),
        raw_api.put("/messages/1", json={"body": "x"}),
        raw_api.post("/messages", json={"body": None}),
        raw_api.post("/messages", content=b"body=x", headers={"content-type": "application/x-www-form-urlencoded"}),
        raw_api.get("/does-not-exist"),
    ]
    for r in probes:
        assert 400 <= r.status_code < 500, (r.request.url, r.status_code)
        assert set(r.json()) == {"error"}
        assert isinstance(r.json()["error"]["code"], str)
        assert_no_leak(r)
