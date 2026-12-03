import pytest

pytestmark = [pytest.mark.stage(12), pytest.mark.suite("security")]


def test_history_is_owner_only(api, unique):
    response = api.post("/messages", json={"body": unique()})
    assert response.status_code == 201
    mid = response.json()["id"]
    path = f"/messages/{mid}/edits"
    assert api.anonymous().get(path).status_code == 401
    assert api.as_new_user().get(path).status_code == 403
