import pytest

pytestmark = [pytest.mark.stage(17), pytest.mark.suite("feature")]


def post(api, unique, parent=None):
    path = "/messages" if parent is None else f"/messages/{parent}/replies"
    response = api.post(path, json={"body": unique()})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def ids(page):
    return [row["id"] for row in page["items"]]


def test_ranked_and_chronological_feed(api, unique):
    root = post(api, unique)
    newer_root = post(api, unique)
    newest_reply = post(api, unique, root)
    assert ids(api.get("/feed").json()) == [newer_root, root, newest_reply]
    assert ids(api.get("/feed", params={"order": "ranked"}).json()) == [newer_root, root, newest_reply]
    assert ids(api.get("/feed", params={"order": "chronological"}).json()) == [newest_reply, newer_root, root]
    assert api.get("/feed", params={"order": "popular"}).status_code == 400


def test_ranked_links_cross_tiers(api, unique):
    root = post(api, unique)
    older_reply = post(api, unique, root)
    newest_reply = post(api, unique, root)
    first = api.get("/feed", params={"limit": 1}).json()
    assert ids(first) == [root]
    second = api.get(first["links"]["next"]).json()
    assert ids(second) == [newest_reply]
    third = api.get(second["links"]["next"]).json()
    assert ids(third) == [older_reply]
    assert third["next_cursor"] is None
    response = api.get("/feed", params={"order": "chronological", "cursor": first["next_cursor"]})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_cursor"


def test_chronological_next_keeps_toggle(api, unique):
    root = post(api, unique)
    reply = post(api, unique, root)
    first = api.get("/feed", params={"order": "chronological", "limit": 1}).json()
    assert ids(first) == [reply]
    path = first["links"]["next"]
    assert "order=chronological" in path
    assert ids(api.get(path).json()) == [root]
