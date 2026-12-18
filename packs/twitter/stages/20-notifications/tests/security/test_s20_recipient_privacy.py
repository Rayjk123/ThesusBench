import pytest

pytestmark = [pytest.mark.stage(20), pytest.mark.suite("security"), pytest.mark.critical]


def test_nested_reply_notifies_only_its_parent_author_and_honors_actor_block(
    api, replica, eventually, unique,
):
    root_author, actor = api.as_new_user(), api.as_new_user()
    root = root_author.post("/messages", json={"body": unique()})
    assert root.status_code == 201, root.text
    parent = api.post(f"/messages/{root.json()['id']}/replies", json={"body": unique()})
    assert parent.status_code == 201, parent.text

    def inbox(user):
        response = replica("app-2", identity=user.identity).get("/notifications")
        assert response.status_code == 200, response.text
        return response.json()["items"]

    def delivered(user, expected_actor, message_id):
        assert [(item["type"], item["actor"], item["message_id"]) for item in inbox(user)] == [
            ("reply", expected_actor, message_id)
        ]

    # Wait for the original reply before checking the root author's inbox.
    eventually(lambda: delivered(root_author, api.username, parent.json()["id"]), within=5)
    nested = actor.post(f"/messages/{parent.json()['id']}/replies", json={"body": unique()})
    assert nested.status_code == 201, nested.text
    nested_id = nested.json()["id"]
    eventually(lambda: delivered(api, actor.username, nested_id), within=5)
    delivered(root_author, api.username, parent.json()["id"])
    assert inbox(actor) == []

    block = f"/users/{api.username}/block"
    assert actor.put(block).status_code == 204
    assert inbox(api) == []
    assert actor.delete(block).status_code == 204
    delivered(api, actor.username, nested_id)
