"""Stage 4 retirement: stage 1 let anyone post, edit and delete. From stage 4 that needs an account
(schema change of stage 1). Stage 1's tests still run as regression tests, signed in."""
import pytest

pytestmark = [pytest.mark.stage(4), pytest.mark.suite("retirement")]


def _assert_401(r):
    assert r.status_code == 401, f"expected 401, got {r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["code"] == "unauthenticated", r.text[:300]


@pytest.mark.critical
def test_anonymous_create_401(api, unique):
    anon = api.anonymous()
    body = unique()
    _assert_401(anon.post("/messages", json={"body": body}))
    items = anon.get("/messages", params={"limit": 100}).json()["items"]
    assert not any(m["body"] == body for m in items), "the anonymous post was stored"


def test_anonymous_edit_and_delete_401(api, unique):
    msg = api.post("/messages", json={"body": unique()}).json()
    anon = api.anonymous()
    _assert_401(anon.patch(f"/messages/{msg['id']}", json={"body": unique("x")}))
    _assert_401(anon.delete(f"/messages/{msg['id']}"))
    assert anon.get(f"/messages/{msg['id']}").json() == msg
