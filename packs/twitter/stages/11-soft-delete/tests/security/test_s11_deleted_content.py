import pytest

pytestmark = [pytest.mark.stage(11), pytest.mark.suite("security"), pytest.mark.critical]


def test_deleted_reply_redacts_body_inside_parent_thread(api, replica, unique):
    reader = api.as_new_user()
    root = api.post("/messages", json={"body": unique()})
    assert root.status_code == 201, root.text
    replies = f"/messages/{root.json()['id']}/replies"
    secret = unique()
    reply = api.post(replies, json={"body": secret})
    assert reply.status_code == 201, reply.text
    reply_id = reply.json()["id"]
    reply_path = f"/messages/{reply_id}"
    child = reader.post(reply_path + "/replies", json={"body": unique()})
    assert child.status_code == 201, child.text

    assert api.delete(reply_path).status_code == 204
    for name in ("app-1", "app-2"):
        anonymous = replica(name, identity=None)
        for path in (reply_path, replies):
            response = anonymous.get(path)
            assert response.status_code == 200, response.text
            assert secret not in response.text
            body = response.json()
            tombstone = body if path == reply_path else body["items"][0]
            assert tombstone["id"] == reply_id
            assert tombstone["body"] == "[deleted]"
            assert tombstone["deleted"] is True
