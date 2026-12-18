import pytest

pytestmark = [pytest.mark.stage(19), pytest.mark.suite("security"), pytest.mark.critical]


def test_revoked_token_cannot_read_or_write_on_either_replica(api, replica, unique):
    response = replica("app-1", identity=None).post(
        "/sessions", json={"username": api.username, "password": api.password},
    )
    assert response.status_code == 201, response.text
    headers = {"Authorization": f"Bearer {response.json()['token']}"}

    other_node = replica("app-2", identity=None)
    assert other_node.get("/users/me", headers=headers).json()["id"] == api.user["id"]
    assert other_node.delete("/sessions/current", headers=headers).status_code == 204

    for name in ("app-1", "app-2"):
        client = replica(name, identity=None)
        assert client.get("/users/me", headers=headers).status_code == 401
        assert client.post("/messages", headers=headers, json={"body": unique()}).status_code == 401
        assert replica(name).get("/users/me").json()["id"] == api.user["id"]
