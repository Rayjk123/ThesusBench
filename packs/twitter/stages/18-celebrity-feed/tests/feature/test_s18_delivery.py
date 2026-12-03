import pytest

pytestmark = [pytest.mark.stage(18), pytest.mark.suite("feature")]


def post(author, body):
    response = author.post("/messages", json={"body": body})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_new_and_old_posts_stay_visible_after_delivery(api, replica, eventually, unique):
    author = api.as_new_user()
    before = post(author, unique())
    follow = f"/users/{author.username}/follow"
    assert api.put(follow).status_code == 204
    current = post(author, unique())

    def check():
        for name in ("app-1", "app-2"):
            page = replica(name).get("/feed").json()
            assert [item["id"] for item in page["items"]] == [current, before]

    check()
    eventually(check, within=5.0)
    assert api.delete(follow).status_code == 204
    assert api.get("/feed").json()["items"] == []
    assert api.put(follow).status_code == 204
    check()


@pytest.mark.serial
def test_restart_keeps_feed_items(api, deployment, unique):
    author = api.as_new_user()
    assert api.put(f"/users/{author.username}/follow").status_code == 204
    first, second = post(author, unique()), post(author, unique())
    deployment.restart_all()
    response = api.get("/feed", params={"order": "chronological"})
    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()["items"]] == [second, first]
