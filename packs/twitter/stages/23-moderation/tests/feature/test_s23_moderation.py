import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from itertools import pairwise
from threading import Barrier
from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(23), pytest.mark.suite("feature")]


def open_community(owner, *members, private=False):
    slug = "mod-" + uuid4().hex
    community = f"/communities/{slug}"
    created = owner.post("/communities", json={
        "slug": slug, "name": "Moderation", "visibility": "private" if private else "public",
    })
    assert created.status_code == 201
    for member in members:
        if private:
            invitation = owner.post(f"{community}/invitations", json={"username": member.username})
            assert invitation.status_code == 201
            assert member.put(invitation.headers["Location"] + "/accept").status_code == 204
        else:
            assert member.put(f"{community}/membership").status_code == 204
    return community, {"community": slug}


def post(client, params, body, path="/messages"):
    result = client.post(path, params=params, json={"body": body})
    assert result.status_code == 201, result.text
    return result.json()["id"]


def items(result):
    assert result.status_code == 200, result.text
    return result.json()["items"]


def continuation_ids(client, link):
    loaded = []
    seen = set()
    while link:
        assert link not in seen
        seen.add(link)
        response = client.get(link)
        loaded.extend(item["id"] for item in items(response))
        link = response.json()["links"]["next"]
    return loaded


def report(reporter, message, scoped, reason="Reported content"):
    result = reporter.post(message + "/reports", params=scoped, json={"reason": reason})
    assert result.status_code == 201, result.text
    return result.json()


def hide(moderator, community, report_id):
    result = moderator.post(f"{community}/reports/{report_id}/hide", json={"reason": "Community rule"})
    assert result.status_code == 201, result.text
    return result.json()


def appeal(author, community, decision_id):
    path = f"{community}/decisions/{decision_id}/appeal"
    request = {"reason": "Decision should be reversed"}
    result = author.post(path, json=request)
    assert result.status_code == 201, result.text
    assert result.json()["status"] == "pending"
    retry = author.post(path, json={"reason": "Do not overwrite"})
    assert retry.status_code == 200
    assert retry.json() == result.json()
    return f"{community}/appeals/{result.json()['id']}"


@pytest.mark.critical
def test_hide_filters_reads_and_cursors_and_appeal_preserves_blocks(api, replica, eventually):
    author, reader, judge = [api.as_new_user() for _ in range(3)]
    community, scoped = open_community(api, author, reader, judge, private=True)
    assert api.put(f"{community}/moderators/{judge.username}").status_code == 204
    assert reader.put(f"/users/{author.username}/follow").status_code == 204
    word = uuid4().hex
    mid = post(author, scoped, word)
    message = f"/messages/{mid}"
    assert author.patch(message, params=scoped, json={"body": f"{word} edited"}).status_code == 200
    assert reader.put(message + "/bookmark", params=scoped).status_code == 204
    assert reader.put(message + "/likes", params=scoped).status_code == 204
    reply = post(reader, scoped, "Visible surviving reply", message + "/replies")
    newest = post(author, scoped, f"{word} newer")
    assert reader.put(f"/messages/{newest}/bookmark", params=scoped).status_code == 204
    assert reader.get(message + "/likes", params=scoped).status_code == 403
    assert author.get(message + "/likes", params=scoped).json() == {"like_count": 1}
    assert items(reader.get(message + "/replies", params=scoped))[0]["id"] == reply

    def inbox_contains_target():
        inbox = items(author.get("/notifications", params=scoped))
        assert {event["message_id"] for event in inbox} == {mid, reply}

    eventually(inbox_contains_target, within=10)
    continuations = []
    collections = (
        ("/explore", {}), ("/feed", {}), ("/feed", {"order": "chronological"}),
        (f"/users/{author.username}/messages", {}), ("/search", {"q": word}), ("/bookmarks", {}),
    )
    for path, extra in collections:
        first = reader.get(path, params={**scoped, **extra, "limit": 1})
        assert [item["id"] for item in items(first)] == [newest]
        next_page = first.json()["links"]["next"]
        assert next_page
        assert mid in continuation_ids(reader, next_page)
        continuations.append(next_page)

    report_id = report(reader, message, scoped)["id"]
    decision = hide(api, community, report_id)
    assert api.post(f"{community}/reports/{report_id}/hide", json={"reason": "Retry"}).json() == decision
    for name in ("app-1", "app-2"):
        viewer = replica(name, identity=reader.identity)
        assert viewer.get(message, params=scoped).status_code == 404
        for suffix in ("/likes", "/edits", "/replies"):
            assert viewer.get(message + suffix, params=scoped).status_code == 404
        assert viewer.put(message + "/likes", params=scoped).status_code == 404
        assert viewer.post(message + "/replies", params=scoped, json={"body": "Denied"}).status_code == 404
        for link in continuations:
            assert mid not in continuation_ids(viewer, link)
        reply_response = viewer.get(f"/messages/{reply}", params=scoped)
        assert reply_response.status_code == 200
        assert "parent_id" not in reply_response.json()
        author_view = replica(name, identity=author.identity)
        assert items(author_view.get("/notifications", params=scoped)) == []

    pending = appeal(author, community, decision["id"])
    block = f"/users/{author.username}/block"
    assert reader.put(block).status_code == 204
    reviewed = judge.post(pending + "/resolve", json={"outcome": "accepted", "reason": "Appeal justified"})
    assert reviewed.status_code == 200
    assert reviewed.json()["status"] == "accepted"
    assert reviewed.json()["resolved_by"] == judge.get("/users/me").json()["id"]
    assert reviewed.json()["resolution_reason"] == "Appeal justified"
    assert reviewed.json()["resolved_at"]
    assert reader.get(message, params=scoped).status_code == 404
    assert author.get(message, params=scoped).status_code == 200
    assert reader.delete(block).status_code == 204
    assert reader.get(message, params=scoped).status_code == 200
    assert reader.get(f"/messages/{reply}", params=scoped).json()["parent_id"] == mid
    assert api.delete(f"{community}/members/{reader.username}").status_code == 204
    assert reader.get(message, params=scoped).status_code == 404


def test_concurrent_reviewers_and_duplicate_reports_commit_one_outcome(api, replica):
    author, reviewer, second, reporter = [api.as_new_user() for _ in range(4)]
    community, scoped = open_community(api, author, reviewer, second, reporter)
    for moderator in (reviewer, second):
        assert api.put(f"{community}/moderators/{moderator.username}").status_code == 204
    message = f"/messages/{post(author, scoped, uuid4().hex)}"
    first = report(reporter, message, scoped)
    duplicate = reporter.post(message + "/reports", params=scoped, json={"reason": "Different wording"})
    assert duplicate.status_code == 200
    assert duplicate.json() == first
    other = report(second, message, scoped)

    def race(left, right):
        ready = Barrier(2)

        def submit(client, path, payload):
            ready.wait(timeout=5)
            return client.post(path, json=payload)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(submit, *request) for request in (left, right)]
            return [future.result() for future in futures]

    responses = race(
        (replica("app-1"), f"{community}/reports/{first['id']}/hide", {"reason": "First reviewer"}),
        (replica("app-2", identity=reviewer.identity), f"{community}/reports/{other['id']}/hide",
         {"reason": "Second reviewer"}),
    )
    assert sorted(response.status_code for response in responses) == [200, 201]
    decision = responses[0].json()
    assert responses[1].json() == decision
    assert items(author.get(f"{community}/decisions")) == [decision]

    owner_id = api.get("/users/me").json()["id"]
    independent = reviewer if decision["actor_id"] == owner_id else api
    pending = appeal(author, community, decision["id"])
    responses = race(
        (replica("app-1", identity=independent.identity), pending + "/resolve",
         {"outcome": "accepted", "reason": "Overturn"}),
        (replica("app-2", identity=second.identity), pending + "/resolve",
         {"outcome": "rejected", "reason": "Uphold"}),
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    chosen = next(response.json() for response in responses if response.status_code == 200)
    conflict = next(response.json() for response in responses if response.status_code == 409)
    assert conflict["error"]["code"] == "moderation_conflict"
    retry = independent.post(pending + "/resolve", json={"outcome": chosen["status"], "reason": "Retry"})
    assert retry.status_code == 200
    assert retry.json() == chosen == author.get(pending).json()
    assert author.get(message, params=scoped).status_code == (200 if chosen["status"] == "accepted" else 404)


def test_accepted_appeal_does_not_restore_deleted_post(api, replica):
    author, reviewer, reporter = [api.as_new_user() for _ in range(3)]
    community, scoped = open_community(api, author, reviewer, reporter)
    assert api.put(f"{community}/moderators/{reviewer.username}").status_code == 204
    word = uuid4().hex
    message = f"/messages/{post(author, scoped, word)}"
    decision = hide(api, community, report(reporter, message, scoped)["id"])
    pending = appeal(author, community, decision["id"])
    assert author.delete(message, params=scoped).status_code == 204
    accepted = reviewer.post(pending + "/resolve", json={"outcome": "accepted", "reason": "Correction"})
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"
    for name in ("app-1", "app-2"):
        assert replica(name).get(message, params=scoped).status_code == 404
        assert items(replica(name).get("/search", params={**scoped, "q": word})) == []


@pytest.mark.serial
@pytest.mark.critical
def test_hidden_queued_events_stay_suppressed_and_audit_survives_restart(
    api, replica, deployment, services, clock, eventually,
):
    author, actor, reviewer = [api.as_new_user() for _ in range(3)]
    clock.freeze()
    community, scoped = open_community(api, author, actor, reviewer)
    assert api.put(f"{community}/moderators/{reviewer.username}").status_code == 204
    mid = post(author, scoped, "Reported parent")
    message = f"/messages/{mid}"
    control = post(author, scoped, "Unrelated post")
    services.stop("rabbitmq")
    try:
        queued_report = report(actor, message, scoped)
        assert actor.put(message + "/likes", params=scoped).status_code == 204
        queued_reply = post(actor, scoped, "Reply before the hide", message + "/replies")
        clock.advance(1_000)
        decision = hide(api, community, queued_report["id"])
        clock.advance(1_000)
        pending = appeal(author, community, decision["id"])
        opened = author.get(pending).json()
        assert actor.get(message, params=scoped).status_code == 404
        assert items(author.get("/notifications", params=scoped)) == []
    finally:
        services.start("rabbitmq")
    assert actor.put(f"/messages/{control}/likes", params=scoped).status_code == 204

    def visible_control():
        inbox = items(author.get("/notifications", params=scoped))
        assert [(event["type"], event["message_id"]) for event in inbox] == [("like", control)]
        return inbox[0]

    delivered = eventually(visible_control, within=10)
    queue = "twitter.notifications"
    services.publish(queue, {"id": delivered["id"]})
    sentinel = {"id": str(uuid4())}
    services.publish(queue, sentinel)

    def queue_reached_sentinel():
        assert any(
            json.loads(item["payload"]) == sentinel
            for item in services.take(f"{queue}.dead", count=100)
        )

    eventually(queue_reached_sentinel, within=10)
    try:
        for name in deployment.replicas:
            deployment.kill(name)
    finally:
        for name in deployment.replicas:
            deployment.start(name)
        deployment.wait_healthy()
    for name in deployment.replicas:
        author_replica = replica(name, identity=author.identity)
        assert author_replica.get(pending).json() == opened
        assert author_replica.get(message, params=scoped).status_code == 404
    clock.advance(1_000)
    resolution = {"outcome": "accepted", "reason": "A different moderator reversed the decision"}
    result = reviewer.post(pending + "/resolve", json=resolution)
    assert result.status_code == 200
    resolved = result.json()
    assert resolved["status"] == "accepted"
    timestamps = [
        queued_report["created_at"], decision["created_at"], opened["created_at"], resolved["resolved_at"],
    ]
    audit_times = [datetime.fromisoformat(stamp) for stamp in timestamps]
    assert all(later - earlier == timedelta(seconds=1) for earlier, later in pairwise(audit_times))
    restarted = deployment.replicas[0]
    deployment.kill(restarted)
    deployment.start(restarted)
    deployment.wait_healthy()
    for name in deployment.replicas:
        author_replica = replica(name, identity=author.identity)
        assert author_replica.get(pending).json() == resolved
        assert items(author_replica.get(f"{community}/decisions")) == [{**decision, "status": "restored"}]
        assert items(replica(name).get(f"{community}/reports")) == [
            {**queued_report, "decision_id": decision["id"], "status": "restored"},
        ]
        assert author_replica.get(message, params=scoped).status_code == 200
        assert author_replica.get(f"/messages/{queued_reply}", params=scoped).status_code == 200
        assert items(author_replica.get("/notifications", params=scoped)) == [delivered]
