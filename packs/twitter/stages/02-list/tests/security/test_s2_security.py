"""Stage 2 security: injection and overflow in the limit parameter."""
import pytest

from theseus.grader.lib.leaks import assert_no_leak

pytestmark = [pytest.mark.stage(2), pytest.mark.suite("security")]


def _assert_limit_400(r):
    assert r.status_code == 400, f"{r.request.url}: {r.status_code} {r.text[:200]}"
    assert r.json()["error"]["code"] == "validation_failed"
    assert_no_leak(r)


@pytest.mark.critical
@pytest.mark.parametrize(
    "query",
    ["limit=100;DROP TABLE messages", "limit=100%3BDROP%20TABLE%20messages", "limit[$gt]=0",
     "limit%5B%24gt%5D=0", "limit=1%20OR%201=1", "limit=50--"],
    ids=["sql_semicolon", "sql_semicolon_encoded", "nosql_gt", "nosql_gt_encoded", "sql_or", "sql_comment"],
)
def test_limit_injection(raw_api, query):
    _assert_limit_400(raw_api.get(f"/messages?{query}"))


@pytest.mark.parametrize("value", ["99999999999999999999", "1e309", "0x10", "1e2"],
                         ids=["huge", "float_overflow", "hex", "exponent"])
def test_limit_odd_numbers(api, value):
    _assert_limit_400(api.get("/messages", params={"limit": value}))


def test_limit_payload_list(api, payloads):
    for payload in payloads.sql_injection:
        _assert_limit_400(api.get("/messages", params={"limit": payload}))


def test_list_still_works_after_injection(api, raw_api, unique):
    raw_api.get("/messages?limit=1;DROP TABLE messages")
    msg = api.post("/messages", json={"body": unique()}).json()
    assert api.get(f"/messages/{msg['id']}").status_code == 200
    assert api.get("/messages", params={"limit": 1}).status_code == 200


def test_list_bodies_returned_as_json(api, payloads, eventually):
    ids = [api.post("/messages", json={"body": p[:280]}).json()["id"] for p in payloads.xss]

    def check():
        r = api.get("/messages", params={"limit": 100})
        assert r.headers["content-type"].split(";")[0].strip().lower() == "application/json"
        assert r.headers.get("x-content-type-options", "").lower() == "nosniff"
        listed = {m["id"]: m["body"] for m in r.json()["items"]}
        for i, p in zip(ids, payloads.xss):
            assert listed.get(i) == p[:280]

    eventually(check, within=1.0)
