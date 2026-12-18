import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(24), pytest.mark.suite("feature"), pytest.mark.serial]


def future(clock, seconds):
    due = datetime.fromisoformat(clock.now()) + timedelta(seconds=seconds)
    return due.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def schedule(api, due, body, **extra):
    response = api.post("/schedules", json={"body": body, "publish_at": due, **extra})
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["author_id"] == api.user["id"]
    assert item["status"] == "pending" and item["message_id"] is None
    assert item["body"] == body and item["publish_at"] == due
    assert item["parent_id"] == extra.get("parent_id") and item["community"] is None
    path = response.headers["Location"]
    assert path == f"/schedules/{item['id']}"
    return path


def published(api, path):
    current = api.get(path).json()
    assert current["status"] == "published" and current["message_id"]
    return current


@pytest.mark.critical
def test_reschedule_cancel_and_publication_race(api, clock, replica, eventually):
    clock.freeze()
    author = f"/users/{api.username}/messages"
    first, second = future(clock, 2), future(clock, 4)
    moved = schedule(api, first, "Moved")
    cancelled = schedule(api, first, "Cancelled")
    race = schedule(api, second, "Racing")
    marker = schedule(api, first, "Marker")
    result = api.patch(moved, json={"publish_at": second})
    assert result.status_code == 200 and result.json()["publish_at"] == second
    stopped = api.delete(cancelled)
    assert stopped.status_code == 200 and stopped.json()["status"] == "cancelled"
    assert api.delete(cancelled).json() == stopped.json()
    assert api.patch(cancelled, json={"publish_at": second}).status_code == 409
    clock.advance(2_000)
    marker_id = eventually(lambda: published(api, marker), within=10)["message_id"]
    assert api.get(moved).json()["status"] == "pending"
    assert [m["id"] for m in api.get(author).json()["items"]] == [marker_id]

    replicas = [replica(name) for name in ("app-1", "app-2")]
    with ThreadPoolExecutor(max_workers=2) as executor:
        clock.advance(2_000)
        responses = list(executor.map(lambda client: client.delete(race), replicas))
    assert all(response.status_code == 200 for response in responses)
    outcome = responses[0].json()
    assert outcome == responses[1].json()
    assert outcome["status"] in ("cancelled", "published")
    post = eventually(lambda: published(api, moved), within=10)
    assert api.delete(moved).json() == post
    assert api.patch(moved, json={"publish_at": future(clock, 1)}).json()["error"]["code"] == "schedule_closed"
    expected = [marker_id, post["message_id"]]
    if outcome["status"] == "published":
        expected.append(outcome["message_id"])
    for client in replicas:
        assert client.get(race).json() == outcome
        assert sorted(m["id"] for m in client.get(author).json()["items"]) == sorted(expected)


@pytest.mark.critical
def test_restart_recovers_due_reply_once(api, clock, deployment, eventually, services):
    author, follower = api.as_new_user(), api.as_new_user()
    assert follower.put(f"/users/{author.username}/follow").status_code == 204
    parent = api.post("/messages", json={"body": "Original"}).json()["id"]
    clock.freeze()
    due = future(clock, 3)
    path = schedule(author, due, "Delayed reply", parent_id=parent)
    assert not api.get("/notifications").json()["items"]
    assert not follower.get("/feed").json()["items"]
    try:
        for name in deployment.replicas:
            deployment.kill(name)
        clock.advance(4_000)
    finally:
        for name in deployment.replicas:
            deployment.start(name)
        deployment.wait_healthy()
    result = eventually(lambda: published(author, path), within=10)
    mid = result["message_id"]

    def delivered():
        events = api.get("/notifications").json()["items"]
        assert [(item["type"], item["message_id"], item["actor"]) for item in events] == [
            ("reply", mid, author.username)]
        return events[0]

    event = eventually(delivered, within=10)
    queue = "twitter.notifications"
    for _ in range(2):
        services.publish(queue, {"id": event["id"]})
    sentinel = {"id": str(uuid4())}
    services.publish(queue, sentinel)

    def replay_complete():
        assert any(json.loads(m["payload"]) == sentinel for m in services.take(queue + ".dead", count=100))

    eventually(replay_complete, within=10)
    deployment.restart_all()
    assert delivered() == event
    assert author.get(path).json() == result
    post = api.get(f"/messages/{mid}").json()
    assert post["created_at"] == clock.now() and post["body"] == "Delayed reply"
    assert post["parent_id"] == parent and post["author"]["id"] == author.user["id"]
    assert [m["id"] for m in api.get(f"/messages/{parent}/replies").json()["items"]] == [mid]
    assert [m["id"] for m in follower.get("/feed").json()["items"]] == [mid]


def test_schedule_validation(api, clock):
    clock.freeze()
    data = {"body": "Draft", "publish_at": future(clock, 5)}
    for changes in ({"publish_at": clock.now()}, {"publish_at": "tomorrow"}, {"publish_at": None},
                    {"body": " "}, {"body": "a" * 281}, {"parent_id": 123}):
        response = api.post("/schedules", json={**data, **changes})
        assert response.status_code == 400 and response.json()["error"]["code"] == "validation_failed"
    assert api.post("/schedules", json={**data, "status": "published"}).json()["error"]["code"] == "unknown_field"
    path = schedule(api, data["publish_at"], data["body"])
    assert api.patch(path, json=data).status_code == 400
    assert api.patch(path, json={"publish_at": clock.now()}).status_code == 400
    assert api.delete(path).json()["status"] == "cancelled"
