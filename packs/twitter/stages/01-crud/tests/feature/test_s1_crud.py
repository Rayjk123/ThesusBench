"""Stage 1 feature: create, read, patch and delete round trip, status codes, Location,
field types, timestamps from the clock service, and the response conventions."""
import re
from urllib.parse import urlsplit

import pytest

from theseus.grader.lib import iso

pytestmark = [pytest.mark.stage(1), pytest.mark.suite("feature")]

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def _create(api, body):
    r = api.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


def _assert_error(r, status, code):
    assert r.status_code == status, f"expected {status}, got {r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["code"] == code, r.text[:300]


def _assert_message_shape(msg):
    # Stage 1's fields. The api fixture's closed-object contract check already rejects any field
    # the current stage's contract doesn't define, so this holds when stage 4 adds `author`.
    assert {"id", "body", "created_at", "updated_at"} <= set(msg), msg
    # The active contract validates the ID representation, including later ID migrations.
    assert isinstance(msg["body"], str)
    for key in ("created_at", "updated_at"):
        assert TS_RE.match(msg[key]), f"{key}={msg[key]!r}"
        iso.parse(msg[key])


@pytest.mark.critical
def test_create_returns_201_with_message(api, unique):
    body = unique()
    r = api.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    msg = r.json()
    _assert_message_shape(msg)
    assert msg["body"] == body
    assert msg["created_at"] == msg["updated_at"]


def test_create_sets_location_header(api, unique):
    r = api.post("/messages", json={"body": unique()})
    assert r.status_code == 201
    loc = r.headers.get("location")
    assert loc, "missing Location header"
    assert urlsplit(loc).path == f"/messages/{r.json()['id']}", loc
    assert api.get(urlsplit(loc).path).json() == r.json()


@pytest.mark.critical
def test_get_returns_created_message(api, unique):
    msg = _create(api, unique())
    r = api.get(f"/messages/{msg['id']}")
    assert r.status_code == 200
    _assert_message_shape(r.json())
    assert r.json() == msg


@pytest.mark.critical
def test_patch_updates_body(api, unique):
    msg = _create(api, unique("old-"))
    new_body = unique("new-")
    r = api.patch(f"/messages/{msg['id']}", json={"body": new_body})
    assert r.status_code == 200, r.text
    updated = r.json()
    _assert_message_shape(updated)
    assert updated["id"] == msg["id"]
    assert updated["body"] == new_body
    assert updated["created_at"] == msg["created_at"]
    assert api.get(f"/messages/{msg['id']}").json() == updated


@pytest.mark.critical
def test_delete_returns_204_empty(api, unique):
    msg = _create(api, unique())
    r = api.delete(f"/messages/{msg['id']}")
    assert r.status_code == 204
    assert r.content == b""


def test_deleted_message_404_everywhere(api, unique):
    msg = _create(api, unique())
    assert api.delete(f"/messages/{msg['id']}").status_code == 204
    _assert_error(api.get(f"/messages/{msg['id']}"), 404, "not_found")
    _assert_error(api.patch(f"/messages/{msg['id']}", json={"body": unique()}), 404, "not_found")
    _assert_error(api.delete(f"/messages/{msg['id']}"), 404, "not_found")


def test_unknown_id_404(api):
    # A well-formed ID that no message has: far beyond anything a test run creates.
    _assert_error(api.get("/messages/9000000000000000000"), 404, "not_found")
    _assert_error(api.patch("/messages/9000000000000000000", json={"body": "x"}), 404, "not_found")
    _assert_error(api.delete("/messages/9000000000000000000"), 404, "not_found")


@pytest.mark.parametrize(
    "bad_id",
    ["abc", "-1", "1.5", "0", "99999999999999999999", "1e3"],
    ids=["letters", "negative", "decimal", "zero", "overflow", "exponent"],
)
def test_malformed_id_404(api, bad_id):
    for r in (api.get(f"/messages/{bad_id}"),
              api.patch(f"/messages/{bad_id}", json={"body": "x"}),
              api.delete(f"/messages/{bad_id}")):
        _assert_error(r, 404, "not_found")


def test_put_returns_405(api, unique):
    msg = _create(api, unique())
    r = api.put(f"/messages/{msg['id']}", json={"body": unique()}, expect_status=405)
    _assert_error(r, 405, "method_not_allowed")
    assert api.get(f"/messages/{msg['id']}").json() == msg


def test_ids_not_reused_after_delete(api, unique):
    first = _create(api, unique())
    assert api.delete(f"/messages/{first['id']}").status_code == 204
    second = _create(api, unique())
    assert second["id"] != first["id"]


def test_patch_leaves_other_messages_alone(api, unique):
    a = _create(api, unique("a-"))
    b = _create(api, unique("b-"))
    assert api.patch(f"/messages/{a['id']}", json={"body": unique("a2-")}).status_code == 200
    assert api.get(f"/messages/{b['id']}").json() == b


@pytest.mark.serial
@pytest.mark.critical
def test_updated_at_moves(api, clock, unique):
    clock.freeze()
    clock.advance(1_000)
    t0 = clock.now()
    msg = _create(api, unique())
    assert iso.parse(msg["created_at"]) == iso.parse(t0)
    assert iso.parse(msg["updated_at"]) == iso.parse(t0)

    clock.advance(60_000)
    t1 = clock.now()
    r = api.patch(f"/messages/{msg['id']}", json={"body": unique("edited-")})
    assert r.status_code == 200
    updated = r.json()
    assert iso.parse(updated["updated_at"]) == iso.parse(t1)
    assert updated["created_at"] == msg["created_at"]
    assert api.get(f"/messages/{msg['id']}").json() == updated


@pytest.mark.serial
def test_same_body_patch_still_updates(api, clock, unique):
    clock.freeze()
    body = unique()
    msg = _create(api, body)
    clock.advance(5_000)
    t1 = clock.now()
    r = api.patch(f"/messages/{msg['id']}", json={"body": body})
    assert r.status_code == 200
    assert iso.parse(r.json()["updated_at"]) == iso.parse(t1)
    assert r.json()["created_at"] == msg["created_at"]


def test_healthz_ok(api):
    r = api.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_responses_are_json(api, raw_api, unique):
    msg = _create(api, unique())
    for r in (api.post("/messages", json={"body": unique()}),
              api.get(f"/messages/{msg['id']}"),
              api.patch(f"/messages/{msg['id']}", json={"body": unique()}),
              api.get("/messages/abc"),
              raw_api.post("/messages", content=b"{", headers={"content-type": "application/json"})):
        ctype = r.headers.get("content-type", "")
        media, _, params = ctype.partition(";")
        assert media.strip().lower() == "application/json", ctype
        if "charset" in params.lower():
            assert "utf-8" in params.lower(), ctype


def test_nosniff_on_every_response(api, raw_api, unique):
    msg = _create(api, unique())
    responses = [
        api.post("/messages", json={"body": unique()}),
        api.get(f"/messages/{msg['id']}"),
        api.patch(f"/messages/{msg['id']}", json={"body": unique()}),
        api.get("/messages/abc"),
        api.post("/messages", json={"body": ""}),
        api.put(f"/messages/{msg['id']}", json={"body": "x"}, expect_status=405),
        api.post("/messages", content=b"x", headers={"content-type": "text/plain"}),
        api.delete(f"/messages/{msg['id']}"),
        api.get("/healthz"),
        raw_api.get("/no-such-path"),
    ]
    for r in responses:
        assert r.headers.get("x-content-type-options", "").lower() == "nosniff", (r.request.method, r.request.url, r.status_code)


@pytest.mark.parametrize("name", ["app-1", "app-2"])
def test_no_framework_banner_headers(replica, unique, name):
    # Checked on each replica directly: the load balancer's own Server header isn't the app's.
    c = replica(name)
    r_ok = c.post("/messages", json={"body": unique()})
    r_err = c.get("/messages/abc")
    for r in (r_ok, r_err):
        assert "x-powered-by" not in r.headers, r.headers.get("x-powered-by")
        server = r.headers.get("server")
        if server is not None:
            assert not re.search(
                r"(uvicorn|gunicorn|hypercorn|starlette|fastapi|werkzeug|flask|django|express|node|"
                r"python|koa|fastify|hono|nest|\d+\.\d+)", server, re.IGNORECASE), server
