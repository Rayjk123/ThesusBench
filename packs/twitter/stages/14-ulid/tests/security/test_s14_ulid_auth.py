import pytest

pytestmark = [pytest.mark.stage(14), pytest.mark.suite("security"), pytest.mark.critical]


def test_canonical_message_routes_enforce_ownership(api, replica, unique):
    other = api.as_new_user()
    original = api.post("/messages", json={"body": unique()})
    assert original.status_code == 201, original.text
    path = original.headers["Location"]
    changed = api.patch(path, json={"body": unique()})
    assert changed.status_code == 200, changed.text

    anonymous = replica("app-2", identity=None)
    assert anonymous.patch(path, json={"body": unique()}).status_code == 401
    assert anonymous.delete(path).status_code == 401
    assert anonymous.get(path + "/edits").status_code == 401

    stranger = replica("app-2", identity=other.identity)
    assert stranger.patch(path, json={"body": unique()}).status_code == 403
    assert stranger.delete(path).status_code == 403
    assert stranger.get(path + "/edits").status_code == 403
    assert stranger.get(path).json() == changed.json()
