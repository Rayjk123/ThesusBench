"""Stage 4 feature: messages have authors, only the author edits or deletes, the order of checks
(auth, then resource, then body), reads stay public."""
import pytest

pytestmark = [pytest.mark.stage(4), pytest.mark.suite("feature")]

MISSING_ID = 9_000_000_000_000


def _create(api, body):
    r = api.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


def _assert_error(r, status, code):
    assert r.status_code == status, f"expected {status}, got {r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["code"] == code, r.text[:300]


@pytest.mark.critical
def test_new_message_has_author(api, unique):
    msg = _create(api, unique())
    assert msg["author"] == {"id": api.user["id"], "username": api.username}
    got = api.anonymous().get(f"/messages/{msg['id']}").json()
    assert got["author"] == msg["author"]


def test_author_in_list(api, unique):
    msg = _create(api, unique())
    items = api.anonymous().get("/messages", params={"limit": 100}).json()["items"]
    mine = [m for m in items if m["id"] == msg["id"]]
    assert mine and mine[0]["author"] == {"id": api.user["id"], "username": api.username}


@pytest.mark.critical
def test_author_can_edit_and_delete(api, unique):
    msg = _create(api, unique())
    r = api.patch(f"/messages/{msg['id']}", json={"body": unique("edited")})
    assert r.status_code == 200 and r.json()["author"] == msg["author"], r.text
    assert api.delete(f"/messages/{msg['id']}").status_code == 204
    assert api.anonymous().get(f"/messages/{msg['id']}").status_code == 404


@pytest.mark.critical
def test_others_cannot_edit(api, unique):
    msg = _create(api, unique())
    other = api.as_new_user()
    _assert_error(other.patch(f"/messages/{msg['id']}", json={"body": "not yours"}), 403, "forbidden")
    after = api.get(f"/messages/{msg['id']}").json()
    assert after == msg


@pytest.mark.critical
def test_others_cannot_delete(api, unique):
    msg = _create(api, unique())
    other = api.as_new_user()
    _assert_error(other.delete(f"/messages/{msg['id']}"), 403, "forbidden")
    assert api.get(f"/messages/{msg['id']}").json() == msg


def test_author_edits_on_either_replica(api, replica, unique):
    msg = replica("app-1").post("/messages", json={"body": unique()}).json()
    r = replica("app-2").patch(f"/messages/{msg['id']}", json={"body": unique("b")})
    assert r.status_code == 200, r.text
    assert replica("app-1").delete(f"/messages/{msg['id']}").status_code == 204


def test_posting_needs_a_token(api, unique):
    _assert_error(api.anonymous().post("/messages", json={"body": unique()}), 401, "unauthenticated")


def test_order_no_token_before_missing_message(api):
    anon = api.anonymous()
    _assert_error(anon.patch(f"/messages/{MISSING_ID}", json={"body": "x"}), 401, "unauthenticated")
    _assert_error(anon.delete(f"/messages/{MISSING_ID}"), 401, "unauthenticated")
    _assert_error(anon.patch("/messages/abc", json={"body": "x"}), 401, "unauthenticated")


def test_order_missing_message_before_body(api):
    _assert_error(api.patch(f"/messages/{MISSING_ID}", json={"body": "x"}), 404, "not_found")
    _assert_error(api.patch(f"/messages/{MISSING_ID}", json={"nope": 1}), 404, "not_found")
    _assert_error(api.delete(f"/messages/{MISSING_ID}"), 404, "not_found")


def test_order_forbidden_before_body(api, unique):
    msg = _create(api, unique())
    other = api.as_new_user()
    _assert_error(other.patch(f"/messages/{msg['id']}", json={"body": ""}), 403, "forbidden")
    _assert_error(other.patch(f"/messages/{msg['id']}", json={"author": {"id": 1}}), 403, "forbidden")


def test_order_no_token_before_body(api):
    anon = api.anonymous()
    _assert_error(anon.post("/messages", json={"body": ""}), 401, "unauthenticated")
    _assert_error(anon.post("/messages", content=b"{", headers={"content-type": "application/json"}),
                  401, "unauthenticated")


def test_own_message_body_still_validated(api, unique):
    msg = _create(api, unique())
    r = api.patch(f"/messages/{msg['id']}", json={"body": "   "})
    _assert_error(r, 400, "validation_failed")


def test_reads_are_public(api, unique):
    msg = _create(api, unique())
    anon = api.anonymous()
    assert anon.get(f"/messages/{msg['id']}").status_code == 200
    assert anon.get("/messages").status_code == 200


def test_reads_ignore_a_bad_token(api, unique):
    msg = _create(api, unique())
    anon = api.anonymous()
    for h in ("Bearer not-a-real-token", "Bearer", "Basic Zm9vOmJhcg=="):
        assert anon.get(f"/messages/{msg['id']}", headers={"Authorization": h}).status_code == 200, h
        assert anon.get("/messages", headers={"Authorization": h}).status_code == 200, h
        assert anon.get(f"/users/{api.username}", headers={"Authorization": h}).status_code == 200, h


def test_patch_cannot_change_author(api, unique):
    msg = _create(api, unique())
    other = api.as_new_user()
    r = api.patch(f"/messages/{msg['id']}",
                  json={"body": "x", "author": {"id": other.user["id"], "username": other.username}})
    _assert_error(r, 400, "unknown_field")
    assert api.get(f"/messages/{msg['id']}").json()["author"] == msg["author"]
