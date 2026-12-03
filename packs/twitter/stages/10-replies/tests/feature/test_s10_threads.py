import pytest

pytestmark = [pytest.mark.stage(10), pytest.mark.suite("feature")]


def post(api, unique, parent=None):
    path = "/messages" if parent is None else f"/messages/{parent}/replies"
    response = api.post(path, json={"body": unique()})
    assert response.status_code == 201, response.text
    assert response.headers["Location"] == f"/messages/{response.json()['id']}"
    return response.json()


def test_thread_pages_are_direct(api, unique):
    author = api.as_new_user()
    root = post(api, unique)
    first = post(author, unique, root["id"])
    second = post(api, unique, root["id"])
    nested = post(api, unique, first["id"])
    path = f"/messages/{root['id']}/replies"
    page = api.anonymous().get(path, params={"limit": 1}).json()
    assert [item["id"] for item in page["items"]] == [second["id"]]
    tail = api.get(page["links"]["next"]).json()
    assert [item["id"] for item in tail["items"]] == [first["id"]]
    assert tail["next_cursor"] is None
    assert first["parent_id"] == root["id"]
    assert first["author"]["username"] == author.username
    assert api.get(f"/messages/{first['id']}").json() == first
    assert [item["id"] for item in api.get(f"/messages/{first['id']}/replies").json()["items"]] == [nested["id"]]
    assert api.get(f"/messages/{first['id']}/replies",
                   params={"cursor": page["next_cursor"]}).status_code == 400


def test_deleted_parent_unlinks_replies(api, unique):
    root = post(api, unique)
    reply = post(api.as_new_user(), unique, root["id"])
    assert api.delete(f"/messages/{root['id']}").status_code == 204
    assert api.get(f"/messages/{root['id']}/replies").status_code == 404
    response = api.get(f"/messages/{reply['id']}")
    assert response.status_code == 200
    assert "parent_id" not in response.json()
    assert response.json()["body"] == reply["body"]
