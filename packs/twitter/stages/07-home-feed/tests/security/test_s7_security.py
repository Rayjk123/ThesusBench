import pytest

pytestmark = [pytest.mark.stage(7), pytest.mark.suite("security")]


def test_feed_requires_session(api):
    assert api.anonymous().get("/feed").status_code == 401


def test_feed_uses_session_identity(api, unique):
    other = api.as_new_user()
    assert other.post("/messages", json={"body": unique()}).status_code == 201
    response = api.get("/feed", params={"user": other.username, "author": other.username},
                       headers={"X-User-Id": str(other.user["id"])})
    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


def test_feed_cursor_is_bound_to_session_user(api, unique):
    other = api.as_new_user()
    for _ in range(2):
        assert api.post("/messages", json={"body": unique()}).status_code == 201
    cursor = api.get("/feed", params={"limit": 1}).json()["next_cursor"]
    assert cursor
    response = other.get("/feed", params={"cursor": cursor})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_cursor"
