"""Stage 5 security: hostile cursors (huge, injected SQL or Mongo operators, from another list) get
400 invalid_cursor quickly and leak nothing; usernames in the new path can't inject either."""
import base64
import time

import pytest

from theseus.grader.lib.leaks import assert_no_leak

pytestmark = [pytest.mark.stage(5), pytest.mark.suite("security")]


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def _assert_bad_cursor(r, started):
    elapsed = time.monotonic() - started
    assert r.status_code == 400, f"{str(r.request.url)[:200]}: {r.status_code} {r.text[:200]}"
    assert r.json()["error"]["code"] == "invalid_cursor", r.text[:300]
    assert_no_leak(r)
    assert elapsed < 2.0, f"took {elapsed:.2f}s"


HOSTILE = {
    "ten_kb": "A" * 10 * 1024,
    "ten_kb_b64_json": _b64('{"t":' + "9" * 7000 + "}"),
    "b64_sql_or": _b64("1 OR 1=1"),
    "b64_sql_drop": _b64("1; DROP TABLE messages;--"),
    "b64_sql_union": _b64("0) UNION SELECT password_hash FROM users--"),
    "b64_mongo_gt": _b64('{"$gt": ""}'),
    "b64_mongo_where": _b64('{"$where": "sleep(5000)"}'),
    "b64_mongo_id": _b64('{"_id": {"$ne": null}, "created_at": {"$lt": "9999"}}'),
    "raw_mongo": '{"$gt":""}',
    "raw_sql": "1' OR '1'='1",
    "nul_byte": "abc\x00def",
    "b64_negative": _b64("[-1,-1]"),
    "b64_huge_numbers": _b64("[1, \"m\", 99999999999999999999999999, 1e309]"),
}


@pytest.mark.critical
@pytest.mark.parametrize("name", list(HOSTILE), ids=list(HOSTILE))
def test_hostile_cursor(api, name):
    for path in ("/messages", f"/users/{api.username}/messages"):
        started = time.monotonic()
        r = api.get(path, params={"cursor": HOSTILE[name], "limit": 100})
        _assert_bad_cursor(r, started)


@pytest.mark.parametrize("query", ["cursor[$gt]=", "cursor%5B%24ne%5D=x", "cursor[]=a"],
                         ids=["mongo_gt", "mongo_ne_encoded", "array"])
def test_bracketed_cursor(raw_api, query):
    started = time.monotonic()
    _assert_bad_cursor(raw_api.get(f"/messages?{query}"), started)


def test_cursor_payload_list(api, payloads):
    for payload in payloads.sql_injection + [str(p) for p in payloads.nosql_injection]:
        started = time.monotonic()
        _assert_bad_cursor(api.get("/messages", params={"cursor": payload}), started)


@pytest.mark.critical
def test_cursor_from_another_endpoint(api, unique):
    for i in range(3):
        assert api.post("/messages", json={"body": unique(f"{i}-")}).status_code == 201
    mine = api.get(f"/users/{api.username}/messages", params={"limit": 1}).json()["next_cursor"]
    global_c = api.get("/messages", params={"limit": 1}).json()["next_cursor"]
    assert mine and global_c
    started = time.monotonic()
    _assert_bad_cursor(api.get("/messages", params={"cursor": mine}), started)
    started = time.monotonic()
    _assert_bad_cursor(api.get("/users/legacy/messages", params={"cursor": global_c}), started)


# (A `..%2f..` traversal or a %00 never reaches the app: nginx answers those 400 itself.)
@pytest.mark.parametrize("name", ["legacy' OR '1'='1", "x%27%20OR%201=1--", '{"$ne":null}', "legacy%20", "LEGACY"],
                         ids=["sql_quote", "sql_encoded", "mongo", "trailing_space", "uppercase"])
def test_username_injection_404(raw_api, name):
    r = raw_api.get(f"/users/{name}/messages")
    assert r.status_code == 404, f"{r.status_code} {r.text[:200]}"
    assert r.json()["error"]["code"] == "not_found"
    assert_no_leak(r)


def test_list_still_works_after_attacks(api, raw_api, unique):
    raw_api.get("/messages?cursor=1%27%3BDROP%20TABLE%20messages%3B--")
    raw_api.get("/messages?cursor[$gt]=")
    msg = api.post("/messages", json={"body": unique()}).json()
    page = api.get(f"/users/{api.username}/messages").json()
    assert [m["id"] for m in page["items"]] == [msg["id"]]
