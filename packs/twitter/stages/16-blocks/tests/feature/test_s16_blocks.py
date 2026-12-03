from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(16), pytest.mark.suite("feature")]


def ids(response):
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def test_block_changes_visibility_on_both_replicas(api, replica):
    author = api.as_new_user()
    word = uuid4().hex
    mid = author.post("/messages", json={"body": word}).json()["id"]
    message = f"/messages/{mid}"
    follow = f"/users/{author.username}/follow"
    block = f"/users/{author.username}/block"
    assert api.put(follow).status_code == 204
    assert api.put(message + "/likes").status_code == 204
    assert api.put(message + "/bookmark").status_code == 204
    assert ids(api.get("/feed")) == [mid]
    assert api.put(block).status_code == 204
    assert api.put(block).status_code == 204
    for node in ("app-1", "app-2"):
        reader = replica(node)
        assert reader.get(message).status_code == 404
        assert mid not in ids(reader.get("/explore", params={"limit": 100}))
        assert ids(reader.get("/search", params={"q": word})) == []
        assert ids(reader.get(f"/users/{author.username}/messages")) == []
        assert ids(reader.get("/feed")) == []
        assert ids(reader.get("/bookmarks")) == []
    assert api.anonymous().get(message).status_code == 200
    assert author.get(message + "/likes").json() == {"like_count": 0}
    assert api.delete(block).status_code == 204
    assert api.delete(block).status_code == 204
    assert ids(api.get("/feed")) == [mid]
    assert ids(api.get("/bookmarks")) == [mid]
    assert author.get(message + "/likes").json() == {"like_count": 1}


def test_mutual_block_survives_one_unblock(api, unique):
    other = api.as_new_user()
    mid = other.post("/messages", json={"body": unique()}).json()["id"]
    path = f"/messages/{mid}"
    first = f"/users/{other.username}/block"
    second = f"/users/{api.username}/block"
    assert api.put(first).status_code == 204
    assert other.put(second).status_code == 204
    assert api.delete(first).status_code == 204
    assert api.get(path).status_code == 404
    assert other.delete(second).status_code == 204
    assert api.get(path).status_code == 200


def test_block_self_and_absent_target(api):
    assert api.put(f"/users/{api.username}/block").status_code == 400
    assert api.delete(f"/users/{api.username}/block").status_code == 400
    assert api.put("/users/unknown_test_xyz/block").status_code == 404
