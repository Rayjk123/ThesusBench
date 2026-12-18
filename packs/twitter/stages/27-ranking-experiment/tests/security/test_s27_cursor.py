import pytest

pytestmark = [pytest.mark.stage(27), pytest.mark.suite("security"), pytest.mark.critical]


def test_experiment_cursor_visibility(api, replica):
    author, viewer = api.as_new_user(), api.as_new_user("exp")
    assert viewer.put(f"/users/{author.username}/follow").status_code == 204
    assert author.post("/messages", json={"body": "older"}).status_code == 201
    assert viewer.post("/messages", json={"body": "newer"}).status_code == 201
    cursor = viewer.get("/feed?limit=1").json()["next_cursor"]
    assert cursor
    for client, order in ((api, "ranked"), (api.as_new_user("exp"), "ranked"), (viewer, "chronological")):
        result = client.get("/feed", params={"cursor": cursor, "order": order})
        assert result.status_code == 400
        assert result.json()["error"]["code"] == "invalid_cursor"
    assert author.put(f"/users/{viewer.username}/block").status_code == 204
    for name in ("app-1", "app-2"):
        reader = replica(name, identity=viewer.identity)
        assert reader.get("/feed", params={"cursor": cursor}).json()["items"] == []
