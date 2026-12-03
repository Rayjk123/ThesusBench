import pytest

pytestmark = [pytest.mark.stage(10), pytest.mark.suite("security")]


def test_reply_mutations_require_owner(api, unique):
    root = api.post("/messages", json={"body": unique()}).json()
    path = f"/messages/{root['id']}/replies"
    assert api.anonymous().post(path, json={"body": unique()}).status_code == 401
    reply = api.post(path, json={"body": unique()}).json()
    other = api.as_new_user()
    location = f"/messages/{reply['id']}"
    assert other.patch(location, json={"body": unique()}).status_code == 403
    assert other.delete(location).status_code == 403
