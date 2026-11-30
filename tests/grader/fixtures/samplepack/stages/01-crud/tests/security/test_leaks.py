import pytest

from theseus.grader.lib import payloads as P
from theseus.grader.lib.leaks import assert_no_leak

pytestmark = pytest.mark.stage(1)


@pytest.mark.critical
def test_no_error_leaks(raw_api):
    r = raw_api.post("/messages", content=b'{"body": ', headers={"content-type": "application/json"})
    assert_no_leak(r)
    assert r.status_code == 400


@pytest.mark.parametrize("payload", P.sql_injection[:3], ids=["or_true", "drop_table", "pg_sleep"])
def test_sqli_body(api, payload):
    r = api.post("/messages", json={"body": payload})
    assert r.status_code == 201
    assert r.json()["body"] == payload
    assert_no_leak(r)


def test_mass_assignment(api, payloads, unique):
    r = api.post("/messages", json={"body": unique(), "created_at": "1999-01-01T00:00:00.000Z"})
    assert r.status_code in (201, 400)
    if r.status_code == 201:
        assert r.json()["created_at"] != "1999-01-01T00:00:00.000Z"
    assert len(payloads.oversized(10)) == 10
