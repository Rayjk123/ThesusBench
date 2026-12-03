import pytest

pytestmark = [pytest.mark.stage(15), pytest.mark.suite("security")]


def test_counts_belong_to_the_message_author(api, unique):
    mid = api.post("/messages", json={"body": unique()}).json()["id"]
    path = f"/messages/{mid}/likes"
    other = api.as_new_user()
    assert api.anonymous().get(path).status_code == 401
    assert api.anonymous().put(path).status_code == 401
    assert other.get(path).status_code == 403
    result = other.put(path, json={"user_id": api.user["id"]})
    assert result.status_code == 400
    assert result.json()["error"]["code"] == "unknown_field"
    assert api.get(path).json() == {"like_count": 0}
