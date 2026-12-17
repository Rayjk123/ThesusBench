import json
from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(20), pytest.mark.suite("feature")]
QUEUE = "twitter.notifications"


def inbox(client, **params):
    response = client.get("/notifications", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def post(client, path, body):
    response = client.post(path, json={"body": body})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_inbox_is_private_and_paginates_distinct_actions(api, eventually, unique):
    actor, unrelated = api.as_new_user(), api.as_new_user()
    mid = post(api, "/messages", unique())
    path = f"/users/{api.username}/follow"
    for _ in range(2):
        assert actor.put(path).status_code == 204
        assert actor.put(f"/messages/{mid}/likes").status_code == 204
    reply = post(actor, f"/messages/{mid}/replies", unique())
    assert api.put(f"/messages/{mid}/likes").status_code == 204
    post(api, f"/messages/{mid}/replies", unique())
    assert api.anonymous().get("/notifications").status_code == 401
    assert inbox(actor)["items"] == []

    def delivered():
        items = inbox(api)["items"]
        assert [(item["type"], item["actor"], item["message_id"]) for item in items] == [
            ("reply", actor.username, reply), ("like", actor.username, mid),
            ("follow", actor.username, None),
        ]
        assert len({item["id"] for item in items}) == 3
        return items

    items = eventually(delivered, within=5)
    first = inbox(api, limit=2)
    assert first["items"] == items[:2]
    assert first["next_cursor"]
    assert unrelated.get("/notifications", params={"cursor": first["next_cursor"]}).status_code == 400
    second = inbox(api, limit=2, cursor=first["next_cursor"])
    assert second["items"] == items[2:]
    assert second["next_cursor"] is None

    assert api.put(f"/users/{actor.username}/block").status_code == 204
    assert inbox(api)["items"] == []


@pytest.mark.serial
def test_broker_outage_keeps_a_pending_action(api, services, deployment, eventually):
    actor = api.as_new_user()
    services.stop("rabbitmq")
    try:
        assert actor.put(f"/users/{api.username}/follow").status_code == 204
        assert inbox(api)["items"] == []
        for name in deployment.replicas:
            deployment.kill(name)
        for name in deployment.replicas:
            deployment.start(name)
        deployment.wait_healthy()
        assert inbox(api)["items"] == []
    finally:
        services.start("rabbitmq")

    def check():
        items = inbox(api)["items"]
        assert [(item["type"], item["actor"]) for item in items] == [("follow", actor.username)]
        return items[0]

    notification = eventually(check, within=5)
    services.publish(QUEUE, {"id": notification["id"]})
    services.publish(QUEUE, {"id": notification["id"]})
    # A failed job after the duplicates waits behind any valid preceding work.
    record_poison(services, eventually)
    assert inbox(api)["items"] == [notification]


def record_poison(services, eventually):
    payload = {"id": str(uuid4())}
    services.publish(QUEUE, payload)

    def dead_lettered():
        for item in services.take(f"{QUEUE}.dead", count=100):
            if json.loads(item["payload"]) == payload:
                assert item["properties"]["headers"]["notification-attempt"] == 3
                return
        raise AssertionError("poison notification did not reach the dead-letter queue")

    eventually(dead_lettered, within=8)


@pytest.mark.serial
def test_dead_letter_does_not_block_real_events(api, services, eventually):
    actor = api.as_new_user()

    follow = f"/users/{api.username}/follow"
    assert actor.put(follow).status_code == 204

    def count_follows(count):
        assert [(item["type"], item["actor"]) for item in inbox(api)["items"]] == [
            ("follow", actor.username)
        ] * count

    eventually(lambda: count_follows(1), within=5)
    record_poison(services, eventually)
    assert actor.delete(follow).status_code == 204
    assert actor.put(follow).status_code == 204
    eventually(lambda: count_follows(2), within=5)
