import pytest

pytestmark = [pytest.mark.stage(8), pytest.mark.suite("security")]


def test_like_write_uses_session(api, unique):
    created = api.post("/messages", json={"body": unique()}).json()
    path = f"/messages/{created['id']}/likes"
    assert api.anonymous().put(path).status_code == 401
    assert api.anonymous().delete(path).status_code == 401
    response = api.put(path, json={"user_id": api.user["id"]})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unknown_field"
    assert api.get(path).json() == {"like_count": 0}
