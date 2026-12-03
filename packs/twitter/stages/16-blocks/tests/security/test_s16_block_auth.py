import pytest

pytestmark = [pytest.mark.stage(16), pytest.mark.suite("security")]


def test_block_requires_session_and_hides_thread(api, unique):
    other = api.as_new_user()
    mid = other.post("/messages", json={"body": unique()}).json()["id"]
    path = f"/messages/{mid}"
    block = f"/users/{other.username}/block"
    assert api.anonymous().put(block).status_code == 401
    assert api.anonymous().delete(block).status_code == 401
    assert api.put(block, json={"blocker_id": api.user["id"]}).status_code == 400
    assert api.put(block).status_code == 204
    assert api.get(path + "/replies").status_code == 404
    assert api.post(path + "/replies", json={"body": unique()}).status_code == 404
    assert api.put(path + "/likes").status_code == 404
    assert api.put(path + "/bookmark").status_code == 404
