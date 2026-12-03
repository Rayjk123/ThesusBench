import pytest

pytestmark = [pytest.mark.stage(9), pytest.mark.suite("feature")]


def post(api, unique):
    response = api.post("/messages", json={"body": unique()})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def items(response):
    assert response.status_code == 200, response.text
    return [row["id"] for row in response.json()["items"]]


@pytest.mark.serial
def test_bookmark_order_and_idempotency(api, clock, unique):
    first, second = post(api, unique), post(api, unique)
    for mid in (first, second, first):
        assert api.put(f"/messages/{mid}/bookmark").status_code == 204
        clock.advance(1000)
    page = api.get("/bookmarks", params={"limit": 1})
    assert items(page) == [second]
    assert items(api.get(page.json()["links"]["next"])) == [first]
    path = f"/messages/{first}/bookmark"
    assert api.delete(path).status_code == 204
    assert api.delete(path).status_code == 204
    assert api.put(path).status_code == 204
    assert items(api.get("/bookmarks")) == [first, second]


def test_deleted_messages_disappear(api, unique):
    author = api.as_new_user()
    mid = post(author, unique)
    path = f"/messages/{mid}"
    assert api.put(path + "/bookmark").status_code == 204
    assert items(api.get("/bookmarks")) == [mid]
    assert author.delete(path).status_code == 204
    assert items(api.get("/bookmarks")) == []
    assert api.put(path + "/bookmark").status_code == 404
