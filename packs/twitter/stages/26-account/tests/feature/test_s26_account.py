from datetime import datetime, timedelta
from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(26), pytest.mark.suite("feature")]


def post(client, body, path="/messages", **kwargs):
    response = client.post(path, json={"body": body}, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()


def export(client):
    result = client.post("/users/me/exports")
    assert result.status_code == 202, result.text
    data = result.json()
    assert data["status"] == "pending" and data["expires_at"] is None
    return "/users/me/exports/" + data["id"]


@pytest.mark.serial
@pytest.mark.critical
def test_export_contents_and_exact_expiry(api, clock, replica, eventually):
    clock.freeze()
    now = clock.now()
    other = api.as_new_user()
    target = post(other, "Third party")
    mid = target["id"]
    assert api.put(f"/users/{other.username}/follow").status_code == 204
    assert api.put(f"/messages/{mid}/likes").status_code == 204
    assert api.put(f"/messages/{mid}/bookmark").status_code == 204
    deleted = post(api, "Removed")
    assert api.delete("/messages/" + deleted["id"]).status_code == 204
    reply = post(api, "My reply", f"/messages/{mid}/replies")
    slug = "export-" + uuid4().hex
    assert api.post("/communities", json={"slug": slug, "name": "Notes", "visibility": "private"}).status_code == 201
    note = post(api, "My note", params={"community": slug})
    path = export(api)
    peer = replica("app-2")

    def ready():
        status = peer.get(path)
        assert status.status_code == 200
        assert status.json()["status"] == "ready"
        return status.json()

    status = eventually(ready, within=10)
    assert status["id"] == path.split("/")[-1]
    assert datetime.fromisoformat(status["expires_at"]) == datetime.fromisoformat(now) + timedelta(days=1)
    clock.advance(86_399_999)
    download = peer.get(path + "/download")
    assert download.status_code == 200
    data = download.json()
    assert data["profile"] == api.get("/users/me").json()
    assert sorted(data["messages"], key=lambda m: m["id"]) == sorted([reply, note], key=lambda m: m["id"])
    assert data["likes"] == data["bookmarks"] == [mid]
    assert data["following"] == [target["author"]["id"]]
    clock.advance(1)
    assert api.get(path).json() == {**status, "status": "expired"}
    assert peer.get(path + "/download").status_code == 410


@pytest.mark.critical
def test_deletion_preserves_threads_and_cleans_audit(api, replica, eventually):
    author = api.as_new_user()
    parent = post(author, "Former parent")
    thread = "/messages/" + parent["id"]
    reply = post(api, "Retained", thread + "/replies")
    leaf = post(author, "Remove me")
    slug = "audit-" + uuid4().hex
    base = "/communities/" + slug
    assert api.post("/communities", json={"slug": slug, "name": "Archive"}).status_code == 201
    assert author.put(base + "/membership").status_code == 204
    scope = {"community": slug}
    mid = post(author, "Moderated", params=scope)["id"]
    report = api.post(f"/messages/{mid}/reports", params=scope, json={"reason": "Private detail"})
    assert report.status_code == 201
    decision = api.post(base + "/reports/" + report.json()["id"] + "/hide", json={"reason": "Private"})
    assert decision.status_code == 201
    assert author.delete("/users/me").status_code == 202
    for name in ("app-1", "app-2"):
        peer = replica(name)
        assert peer.get("/users/" + author.username).status_code == 404
        assert peer.get("/messages/" + leaf["id"]).status_code == 404
        tombstone = peer.get(thread).json()
        assert tombstone["body"] == "[deleted]" and tombstone["deleted"] is True
        assert tombstone["author"]["username"] == "deleted"
        assert peer.get("/messages/" + reply["id"]).json() == reply

    def redacted():
        [audit] = api.get(base + "/reports").json()["items"]
        assert audit["decision_id"] == decision.json()["id"]
        assert audit["status"] == "hidden" and audit["reason"] == "[deleted]"

    eventually(redacted, within=10)


@pytest.mark.serial
def test_restart_does_not_publish_deleted_activity(api, services, deployment, clock, eventually):
    clock.freeze()
    due = datetime.fromisoformat(clock.now()) + timedelta(minutes=1)
    actor, control = api.as_new_user(), api.as_new_user()
    marker = uuid4().hex
    services.stop("rabbitmq")
    try:
        assert actor.put(f"/users/{api.username}/follow").status_code == 204
        publish_at = due.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        check = control.post("/schedules", json={"body": marker + " control", "publish_at": publish_at})
        assert check.status_code == 201, check.text
        job = actor.post("/schedules", json={"body": marker, "publish_at": publish_at})
        assert job.status_code == 201, job.text
        path = export(actor)
        assert actor.delete("/users/me").status_code == 202
        for name in deployment.replicas:
            deployment.kill(name)
        clock.advance(60_000)
        for name in deployment.replicas:
            deployment.start(name)
        deployment.wait_healthy()
    finally:
        services.start("rabbitmq")
    assert actor.get(path + "/download").status_code == 401
    assert control.put(f"/users/{api.username}/follow").status_code == 204

    def delivered():
        assert [item["actor"] for item in api.get("/notifications").json()["items"]] == [control.username]
        assert control.get(check.headers["Location"]).json()["status"] == "published"
        results = api.get("/search", params={"q": marker}).json()["items"]
        assert [item["body"] for item in results] == [marker + " control"]

    eventually(delivered, within=10)
