import pytest

pytestmark = [pytest.mark.stage(6), pytest.mark.suite("security")]


def test_follow_requires_actor_session(api):
    path = "/users/legacy/follow"
    assert api.anonymous().put(path).status_code == 401
    assert api.anonymous().delete(path).status_code == 401


def test_body_fields_rejected(api):
    result = api.put("/users/legacy/follow", json={"follower_id": api.user["id"]})
    assert result.status_code == 400
    assert result.json()["error"]["code"] == "unknown_field"
