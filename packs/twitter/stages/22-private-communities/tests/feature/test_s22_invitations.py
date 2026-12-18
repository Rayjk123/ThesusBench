import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(22), pytest.mark.suite("feature")]


def private_community(api):
    slug = "invite-" + uuid4().hex
    resource = f"/communities/{slug}"
    created = api.post("/communities", json={"slug": slug, "name": "Invite only", "visibility": "private"})
    assert created.status_code == 201
    assert created.headers["Location"] == resource
    return slug, resource


def invite(owner, community, recipient, **options):
    created = owner.post(f"{community}/invitations", json={"username": recipient.username, **options})
    assert created.status_code == 201, created.text
    invitation = created.json()
    assert invitation["status"] == "pending"
    assert invitation["username"] == recipient.username
    assert created.headers["Location"] == f"{community}/invitations/{invitation['id']}"
    return created.headers["Location"]


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


@pytest.mark.serial
def test_invitation_recipient_expiry_decline_and_revocation(api, clock):
    member, outsider = api.as_new_user(), api.as_new_user()
    clock.freeze()
    _, community = private_community(api)
    pending = invite(api, community, member, expires_in=2)
    assert member.get(pending).json() == api.get(pending).json()
    denied = outsider.get(pending)
    error(denied, 404, "not_found")
    error(outsider.put(pending + "/accept"), 404, "not_found")
    assert member.get(community).status_code == 404
    clock.advance(2_000)
    assert member.get(pending).json()["status"] == "expired"
    error(member.put(pending + "/accept"), 409, "invitation_inactive")
    assert member.get(community).status_code == 404

    declined = invite(api, community, member)
    assert member.put(declined + "/decline").status_code == 204
    assert member.put(declined + "/decline").status_code == 204
    error(member.put(declined + "/accept"), 409, "invitation_inactive")
    revoked = invite(api, community, member)
    assert api.delete(revoked).status_code == 204
    error(member.put(revoked + "/accept"), 409, "invitation_inactive")
    assert member.get(community).status_code == 404

    accepted = invite(api, community, member)
    assert member.put(accepted + "/accept").status_code == 204
    assert member.put(accepted + "/accept").status_code == 204
    assert member.get(community).status_code == 200
    error(api.post(f"{community}/invitations", json={"username": member.username}), 409, "already_member")
    error(api.delete(accepted), 409, "invitation_inactive")
    assert api.delete(f"{community}/members/{member.username}").status_code == 204
    assert api.get(accepted).json()["status"] == "revoked"
    error(member.put(accepted + "/accept"), 409, "invitation_inactive")
    assert member.get(community).status_code == 404
    assert member.put(invite(api, community, member) + "/accept").status_code == 204
    assert member.get(community).status_code == 200


def test_concurrent_invitation_actions_commit_one_outcome(api, replica):
    member = api.as_new_user()
    _, community = private_community(api)
    invitation = invite(api, community, member)
    ready = Barrier(2)

    def transition(client, action):
        ready.wait(timeout=5)
        return client.put(invitation + "/" + action)

    with ThreadPoolExecutor(max_workers=2) as executor:
        accept = executor.submit(transition, replica("app-1", identity=member.identity), "accept")
        decline = executor.submit(transition, replica("app-2", identity=member.identity), "decline")
        accepted, declined = accept.result(), decline.result()
    assert sorted([accepted.status_code, declined.status_code]) == [204, 409]
    access = member.get(community)
    if accepted.status_code == 204:
        error(declined, 409, "invitation_inactive")
        assert member.get(invitation).json()["status"] == "accepted"
        assert access.status_code == 200
    else:
        error(accepted, 409, "invitation_inactive")
        assert member.get(invitation).json()["status"] == "declined"
        assert access.status_code == 404


@pytest.mark.serial
def test_revocation_suppresses_queued_notifications_before_delivery(api, services, eventually):
    former, active = api.as_new_user(), api.as_new_user()
    slug, community = private_community(api)
    scoped = {"community": slug}
    for member in (former, active):
        assert member.put(invite(api, community, member) + "/accept").status_code == 204
    created = api.post("/messages", params=scoped, json={"body": "Private post"})
    assert created.status_code == 201
    path = f"/messages/{created.json()['id']}"
    services.stop("rabbitmq")
    try:
        assert former.put(path + "/likes", params=scoped).status_code == 204
        reply = former.post(path + "/replies", params=scoped, json={"body": "Queued private reply"})
        assert reply.status_code == 201
        assert api.delete(f"{community}/members/{former.username}").status_code == 204
    finally:
        services.start("rabbitmq")
    assert active.put(path + "/likes", params=scoped).status_code == 204
    assert active.post(path + "/replies", params=scoped, json={"body": "Visible private reply"}).status_code == 201

    def delivered_control():
        inbox = api.get("/notifications", params=scoped).json()["items"]
        assert {(event["actor"], event["type"]) for event in inbox} == {
            (active.username, "like"), (active.username, "reply")
        }
        assert len(inbox) == 2
        return inbox

    inbox = eventually(delivered_control, within=10)
    # Retry a real delivery and let it pass through the queue before re-admitting the actor.
    queue = "twitter.notifications"
    services.publish(queue, {"id": inbox[0]["id"]})
    sentinel = {"id": str(uuid4())}
    services.publish(queue, sentinel)

    def queue_processed():
        assert any(
            json.loads(item["payload"]) == sentinel
            for item in services.take(f"{queue}.dead", count=100)
        )

    eventually(queue_processed, within=10)
    assert former.put(invite(api, community, former) + "/accept").status_code == 204
    delivered_control()
