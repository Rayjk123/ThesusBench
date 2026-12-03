import pytest

pytestmark = [pytest.mark.stage(7), pytest.mark.suite("feature")]


def post(client, body):
    response = client.post("/messages", json={"body": body})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def items(client, path="/feed", **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_empty_and_own_feed(api, unique):
    assert items(api) == []
    mid = post(api, unique())
    assert [item["id"] for item in items(api)] == [mid]


def test_follow_graph_and_messages_are_live(api, replica, unique):
    author, excluded = api.as_new_user(), api.as_new_user()
    own, existing = post(api, unique()), post(author, unique())
    post(excluded, unique())
    path = f"/users/{author.username}/follow"
    assert api.put(path).status_code == 204
    newest = post(author, unique())
    body = unique()
    assert author.patch(f"/messages/{existing}", json={"body": body}).status_code == 200
    for n in ("app-1", "app-2"):
        rows = items(replica(n))
        assert [item["id"] for item in rows] == [newest, existing, own]
        assert rows[1]["body"] == body
    assert author.delete(f"/messages/{newest}").status_code == 204
    assert [item["id"] for item in items(api)] == [existing, own]
    assert api.delete(path).status_code == 204
    for n in ("app-1", "app-2"):
        assert [item["id"] for item in items(replica(n))] == [own]


def test_mid_walk_unfollow(api, unique):
    author = api.as_new_user()
    own = post(api, unique())
    post(author, unique())
    newest = post(author, unique())
    path = f"/users/{author.username}/follow"
    assert api.put(path).status_code == 204
    first = api.get("/feed", params={"limit": 1}).json()
    assert first["items"][0]["id"] == newest
    assert api.delete(path).status_code == 204
    assert [item["id"] for item in items(api, cursor=first["next_cursor"])] == [own]


@pytest.mark.serial
def test_explore_lists_public_messages(api, unique):
    older, newer = post(api, unique()), post(api, unique())
    first = api.anonymous().get("/explore", params={"limit": 1}).json()
    assert [item["id"] for item in first["items"]] == [newer]
    assert first["links"]["next"].startswith("/explore?")
    assert first["next_cursor"]
    second = api.anonymous().get(first["links"]["next"])
    assert second.status_code == 200
    assert [item["id"] for item in second.json()["items"]] == [older]


def test_feed_cursor_advances(api, unique):
    older, newer = post(api, unique()), post(api, unique())
    first = api.get("/feed", params={"limit": 1}).json()
    assert [item["id"] for item in first["items"]] == [newer]
    assert first["next_cursor"]
    assert [item["id"] for item in items(api, cursor=first["next_cursor"])] == [older]


@pytest.mark.serial
def test_explore_walk_survives_writes(api, unique):
    expected = [post(api, unique()) for _ in range(4)][::-1]
    first = api.anonymous().get("/explore", params={"limit": 2}).json()
    assert [item["id"] for item in first["items"]] == expected[:2]
    post(api, unique())
    assert api.delete(f"/messages/{expected[1]}").status_code == 204
    second = api.anonymous().get(first["links"]["next"])
    assert second.status_code == 200
    assert [item["id"] for item in second.json()["items"]] == expected[2:]


@pytest.mark.parametrize(("query", "code"), [
    ({"limit": 0}, "validation_failed"),
    ({"offset": 0}, "offset_not_supported"),
    ({"cursor": ""}, "invalid_cursor"),
    ({"cursor": "unissued"}, "invalid_cursor"),
])
def test_explore_retains_list_validation(api, query, code):
    response = api.anonymous().get("/explore", params=query)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
