from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = [pytest.mark.stage(6), pytest.mark.suite("feature")]


def follow_path(user):
    return f"/users/{user.username}/follow"


def test_counts_and_idempotency(api, eventually):
    other = api.as_new_user()
    path = follow_path(other)

    def check(n):
        assert api.get("/users/me").json()["following_count"] == n
        assert api.get(f"/users/{other.username}").json()["followers_count"] == n

    for verb, expected in ((api.put, 1), (api.delete, 0)):
        assert verb(path).status_code == 204
        assert verb(path).status_code == 204
        eventually(lambda: check(expected), within=1.0)


def test_concurrent_follows(api, eventually):
    other = api.as_new_user()
    with ThreadPoolExecutor(max_workers=50) as workers:
        statuses = list(workers.map(lambda _: api.put(follow_path(other)).status_code, range(50)))
    assert statuses == [204] * 50

    def check():
        assert other.get("/users/me").json()["followers_count"] == 1
        page = other.get(f"/users/{other.username}/followers").json()
        assert [item["id"] for item in page["items"]] == [api.user["id"]]

    eventually(check, within=1.0)


@pytest.mark.serial
def test_order_and_refollow(api, clock):
    first, second, third = (api.as_new_user() for _ in range(3))
    for user in (first, second, third):
        assert api.put(follow_path(user)).status_code == 204
        clock.advance(1000)
    path = f"/users/{api.username}/following"
    page = api.anonymous().get(path, params={"limit": 2}).json()
    assert [item["id"] for item in page["items"]] == [third.user["id"], second.user["id"]]
    last = api.get(page["links"]["next"]).json()
    assert [item["id"] for item in last["items"]] == [first.user["id"]]
    assert last["next_cursor"] is None
    assert api.delete(follow_path(first)).status_code == 204
    assert api.put(follow_path(first)).status_code == 204
    assert api.get(path).json()["items"][0]["id"] == first.user["id"]


def test_self_unknown_and_legacy(api):
    error = api.put(follow_path(api))
    assert error.status_code == 400
    assert error.json()["error"]["details"][0]["field"] == "username"
    assert api.put("/users/abc_missing_xyz/follow").status_code == 404
    assert api.delete("/users/abc_missing_xyz/follow").status_code == 404
    assert api.put("/users/legacy/follow").status_code == 204
