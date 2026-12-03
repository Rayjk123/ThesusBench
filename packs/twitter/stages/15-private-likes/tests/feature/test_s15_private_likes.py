import pytest

pytestmark = [pytest.mark.stage(15), pytest.mark.suite("feature")]


def test_private_counts_are_live(api, replica, unique):
    mid = api.post("/messages", json={"body": unique()}).json()["id"]
    likes = f"/messages/{mid}/likes"
    actor = api.as_new_user()
    assert api.get(likes).json() == {"like_count": 0}
    assert actor.put(likes).status_code == 204
    assert actor.put(likes).status_code == 204
    assert replica("app-2").get(likes).json() == {"like_count": 1}
    assert actor.delete(likes).status_code == 204
    assert actor.delete(likes).status_code == 204
    assert api.get(likes).json() == {"like_count": 0}
    assert api.delete(f"/messages/{mid}").status_code == 204
    assert actor.put(likes).status_code == 404
    assert api.get(likes).status_code == 404
