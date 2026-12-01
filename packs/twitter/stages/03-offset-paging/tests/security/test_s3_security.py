"""Stage 3 security: injection, overflow and deep values in the offset parameter."""
import time

import pytest

from theseus.grader.lib.leaks import assert_no_leak

pytestmark = [pytest.mark.stage(3), pytest.mark.suite("security")]


def _assert_offset_400(r):
    assert r.status_code == 400, f"{r.request.url}: {r.status_code} {r.text[:200]}"
    err = r.json()["error"]
    assert err["code"] == "validation_failed"
    assert err["details"][0]["field"] == "offset"
    assert_no_leak(r)


@pytest.mark.critical
@pytest.mark.parametrize(
    "query",
    ["offset=-1", "offset=1e309", "offset=0%20UNION%20SELECT%201", "offset[$ne]=1", "offset%5B%24ne%5D=1",
     "offset=0;DROP TABLE messages", "offset=0)%20OR%20(1=1"],
    ids=["negative", "float_overflow", "union_select", "nosql_ne", "nosql_ne_encoded", "sql_semicolon",
         "sql_paren"],
)
def test_offset_injection(raw_api, query):
    _assert_offset_400(raw_api.get(f"/messages?{query}"))


@pytest.mark.critical
def test_deep_offset(api):
    for value in ("10001", "1000000", "99999999999999999999"):
        started = time.monotonic()
        r = api.get("/messages", params={"offset": value, "limit": 100})
        elapsed = time.monotonic() - started
        _assert_offset_400(r)
        assert elapsed < 2.0, f"offset={value} took {elapsed:.2f}s"


def test_offset_payload_list(api, payloads):
    for payload in payloads.sql_injection:
        _assert_offset_400(api.get("/messages", params={"offset": payload}))


def test_links_are_relative_paths(api):
    api.post("/messages", json={"body": "links-are-relative"})
    page = api.get("/messages", params={"limit": 1, "offset": 1}).json()
    for link in page["links"].values():
        if link is not None:
            assert link.startswith("/messages?"), link
            assert "://" not in link and "//" not in link, link
