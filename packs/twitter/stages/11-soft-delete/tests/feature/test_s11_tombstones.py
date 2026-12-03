import pytest

pytestmark = [pytest.mark.stage(11), pytest.mark.suite("feature")]


def created(api, path, body):
    response = api.post(path, json={"body": body})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_deleted_parent_keeps_thread(api, replica, unique):
    root = created(api, "/messages", unique())
    path = f"/messages/{root}"
    author = api.as_new_user()
    reply = created(author, path + "/replies", unique())
    assert api.put(path + "/bookmark").status_code == 204
    assert api.delete(path).status_code == 204
    for node in ("app-1", "app-2"):
        reader = replica(node)
        tombstone = reader.get(path).json()
        assert tombstone["body"] == "[deleted]"
        assert tombstone["deleted"] is True
        assert tombstone["id"] == root
        assert [row["id"] for row in reader.get(path + "/replies").json()["items"]] == [reply]
        assert reader.get(f"/messages/{reply}").json()["parent_id"] == root
        assert root not in [row["id"] for row in reader.get("/bookmarks").json()["items"]]
        assert root not in [row["id"] for row in reader.get("/feed").json()["items"]]
        assert root not in [row["id"] for row in reader.get("/explore", params={"limit": 100}).json()["items"]]
        assert root not in [row["id"] for row in reader.get(f"/users/{api.username}/messages").json()["items"]]
    assert api.delete(path).status_code == 404
    assert api.patch(path, json={"body": unique()}).status_code == 404
    assert api.post(path + "/replies", json={"body": unique()}).status_code == 404


def test_deleted_leaf_is_absent(api, unique):
    root = created(api, "/messages", unique())
    thread = f"/messages/{root}/replies"
    reply = created(api, thread, unique())
    assert api.delete(f"/messages/{reply}").status_code == 204
    assert api.get(f"/messages/{reply}").status_code == 404
    assert api.get(thread).json()["items"] == []
