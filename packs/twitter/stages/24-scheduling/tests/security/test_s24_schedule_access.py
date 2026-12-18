from datetime import datetime, timedelta
from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(24), pytest.mark.suite("security"), pytest.mark.critical, pytest.mark.serial]


def draft(clock):
    due = datetime.fromisoformat(clock.now()) + timedelta(seconds=3)
    return {"body": uuid4().hex, "publish_at": due.isoformat(timespec="milliseconds").replace("+00:00", "Z")}


def test_schedule_is_owner_only(api, replica, clock):
    other = api.as_new_user()
    clock.freeze()
    data = draft(clock)
    assert api.anonymous().post("/schedules", json=data).status_code == 401
    created = api.post("/schedules", json=data)
    assert created.status_code == 201
    path = created.headers["Location"]
    for name in ("app-1", "app-2"):
        assert replica(name).get(path).json() == created.json()
        for identity, status in ((None, 401), (other.identity, 404)):
            client = replica(name, identity=identity)
            for result in (client.get(path), client.patch(path, json={"publish_at": data["publish_at"]}),
                           client.delete(path)):
                assert result.status_code == status
                assert data["body"] not in result.text
        assert replica(name).get(path).json() == created.json()
    for viewer in (api, other):
        assert not viewer.get(f"/users/{api.username}/messages").json()["items"]
        assert not viewer.get("/search", params={"q": data["body"]}).json()["items"]
    assert api.delete(path).json()["status"] == "cancelled"


def test_revoked_membership_is_terminal(api, clock, eventually):
    member = api.as_new_user()
    slug = "sched-" + uuid4().hex
    base, scope = f"/communities/{slug}", {"community": slug}
    assert api.post("/communities", json={"slug": slug, "name": "Private", "visibility": "private"}).status_code == 201

    def admit():
        invitation = api.post(base + "/invitations", json={"username": member.username})
        assert member.put(invitation.headers["Location"] + "/accept").status_code == 204

    clock.freeze()
    data = draft(clock)
    assert member.post("/schedules", params=scope, json=data).status_code == 404
    admit()
    result = member.post("/schedules", params=scope, json=data)
    assert result.status_code == 201 and result.json()["community"] == slug
    path = result.headers["Location"]
    assert api.get(path).status_code == 404
    assert api.delete(f"{base}/members/{member.username}").status_code == 204
    control = api.post("/schedules", params=scope, json={**data, "body": "Allowed"}).headers["Location"]
    clock.advance(3_000)

    def processed():
        job = member.get(path).json()
        assert job["status"] == "failed" and job["message_id"] is None
        allowed = api.get(control).json()
        assert allowed["status"] == "published"
        return allowed["message_id"]

    mid = eventually(processed, within=10)
    admit()
    clock.advance(1_000)
    assert member.delete(path).json()["status"] == "failed"
    assert [m["id"] for m in member.get("/explore", params=scope).json()["items"]] == [mid]
    assert api.get(f"/messages/{mid}").status_code == 404


def test_reply_rechecks_block_deletion_and_moderation(api, clock, eventually):
    author, blocked = api.as_new_user(), api.as_new_user()
    slug = "sched-" + uuid4().hex
    base, scope = f"/communities/{slug}", {"community": slug}
    assert api.post("/communities", json={"slug": slug, "name": "Review"}).status_code == 201
    for client in (author, blocked):
        assert client.put(base + "/membership").status_code == 204
    clock.freeze()
    jobs = []
    for action in ("delete", "hide", "block"):
        owner = blocked if action == "block" else api
        mid = owner.post("/messages", params=scope, json={"body": action}).json()["id"]
        resource = f"/messages/{mid}"
        data = {**draft(clock), "parent_id": mid}
        assert author.post("/schedules", json=data).status_code == 404
        jobs.append(author.post("/schedules", params=scope, json=data).headers["Location"])
        if action == "block":
            assert owner.put(f"/users/{author.username}/block").status_code == 204
        elif action == "delete":
            assert owner.delete(resource, params=scope).status_code == 204
        else:
            report = author.post(resource + "/reports", params=scope, json={"reason": "Review"})
            decision = api.post(base + "/reports/" + report.json()["id"] + "/hide", json={"reason": "Hidden"})
            assert decision.status_code == 201
        assert author.post("/schedules", params=scope, json=data).status_code == 404
    clock.advance(3_000)

    def failed():
        for path in jobs:
            job = author.get(path).json()
            assert job["status"] == "failed" and job["message_id"] is None

    eventually(failed, within=10)
    assert not author.get(f"/users/{author.username}/messages", params=scope).json()["items"]
    assert not api.get("/notifications", params=scope).json()["items"]
