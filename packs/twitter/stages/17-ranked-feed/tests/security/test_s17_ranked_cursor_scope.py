import pytest

pytestmark = [pytest.mark.stage(17), pytest.mark.suite("security"), pytest.mark.critical]


def test_ranked_feed_cursor_cannot_cross_viewers_or_orderings(api, replica, unique):
    other = api.as_new_user()
    for _ in range(2):
        response = api.post("/messages", json={"body": unique()})
        assert response.status_code == 201, response.text
    assert other.put(f"/users/{api.username}/follow").status_code == 204

    page = api.get("/feed", params={"order": "ranked", "limit": 1})
    assert page.status_code == 200, page.text
    cursor = page.json()["next_cursor"]
    assert cursor
    own = replica("app-2").get("/feed", params={"order": "ranked", "cursor": cursor})
    assert own.status_code == 200, own.text
    assert len(own.json()["items"]) == 1

    for client, order in ((replica("app-2", identity=other.identity), "ranked"),
                          (replica("app-2"), "chronological")):
        response = client.get("/feed", params={"order": order, "cursor": cursor})
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "invalid_cursor"
