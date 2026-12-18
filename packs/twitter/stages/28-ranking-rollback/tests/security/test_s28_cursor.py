import pytest

pytestmark = [pytest.mark.stage(28), pytest.mark.suite("security"), pytest.mark.critical]


def test_restored_walk_respects_removal(api, replica):
    viewer = api.as_new_user("exp")
    assert viewer.put(f"/users/{api.username}/follow").status_code == 204
    old = api.post("/messages", json={"body": "old"}).json()["id"]
    assert viewer.post("/messages", json={"body": "new"}).status_code == 201
    page = viewer.get("/feed?limit=1").json()
    path = page["links"]["next"]
    assert viewer.get(path).json()["items"][0]["id"] == old
    assert api.delete("/messages/" + old).status_code == 204
    for name in ("app-1", "app-2"):
        assert replica(name, identity=viewer.identity).get(path).json()["items"] == []
