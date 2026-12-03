import pytest

pytestmark = [pytest.mark.stage(9), pytest.mark.suite("security")]


def test_bookmarks_are_private(api, unique):
    other = api.as_new_user()
    mids = [api.post("/messages", json={"body": unique()}).json()["id"] for _ in range(2)]
    for mid in mids:
        path = f"/messages/{mid}/bookmark"
        assert api.anonymous().put(path).status_code == 401
        assert api.anonymous().delete(path).status_code == 401
        assert api.put(path).status_code == 204
    assert api.anonymous().get("/bookmarks").status_code == 401
    page = api.get("/bookmarks", params={"limit": 1}).json()
    assert page["next_cursor"]
    response = other.get("/bookmarks", params={"user": api.username}, headers={"X-User-Id": str(api.user["id"])})
    assert response.status_code == 200
    assert response.json()["items"] == []
    foreign = other.get("/bookmarks", params={"cursor": page["next_cursor"]})
    assert foreign.status_code == 400
    assert foreign.json()["error"]["code"] == "invalid_cursor"
