from datetime import datetime, timedelta
from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(29), pytest.mark.suite("security"), pytest.mark.critical]


def pair(owner, other):
    source, dest = uuid4().hex, uuid4().hex
    for client, slug, visibility in [(owner, source, "private"), (other, dest, "public")]:
        data = {"slug": slug, "name": "Test", "visibility": visibility}
        assert client.post("/communities", json=data).status_code == 201
    return source, dest, f"/communities/{source}/merges/{dest}"


def admit(owner, slug, member):
    invitation = owner.post(f"/communities/{slug}/invitations", json={"username": member.username})
    assert member.put(invitation.headers["Location"] + "/accept").status_code == 204


def test_imported_audience(api, replica):
    other, overlap, banned = (api.as_new_user() for _ in range(3))
    source, dest, merge = pair(api, other)
    for member in (overlap, banned):
        admit(api, source, member)
        assert member.put(f"/communities/{dest}/membership").status_code == 204
    assert api.put(f"/communities/{source}/moderators/{overlap.username}").status_code == 204
    assert other.put(f"/communities/{dest}/moderators/{banned.username}").status_code == 204
    assert api.put(f"/communities/{source}/bans/{banned.username}").status_code == 204
    post = api.post("/messages", params={"community": source}, json={"body": "cutoversecret"}).json()
    path = "/messages/" + post["id"]
    assert other.put(merge).json()["status"] == "pending"
    assert api.put(merge).json()["status"] == "merged"
    assert overlap.get(f"/communities/{dest}/reports").status_code == 403
    for name in ("app-1", "app-2"):
        client = replica(name, identity=other.identity)
        for slug in (source, dest):
            scope = {"community": slug}
            info = client.get(f"/communities/{slug}").json()
            assert info["slug"] == dest and info["visibility"] == "private"
            assert client.get(path, params=scope).status_code == 404
            assert client.get("/search", params={**scope, "q": "cutoversecret"}).json()["items"] == []
            assert overlap.get(path, params=scope).json()["community"] == dest
            for outsider in (api, banned, api.anonymous()):
                assert outsider.get(f"/communities/{slug}").status_code == 404
                assert outsider.get(path, params=scope).status_code == 404
    assert api.put(merge + "/open").status_code == 404
    assert other.put(merge + "/open").status_code == 204
    assert other.get(path, params={"community": source}).json()["id"] == post["id"]
    assert banned.get(path, params={"community": dest}).status_code == 404


@pytest.mark.serial
def test_schedule_requires_both_permissions(api, clock, eventually):
    other, revoked = api.as_new_user(), api.as_new_user()
    source, dest, merge = pair(api, other)
    admit(api, source, revoked)
    for member in (api, revoked):
        assert member.put(f"/communities/{dest}/membership").status_code == 204
    clock.freeze()
    due = (datetime.fromisoformat(clock.now()) + timedelta(seconds=4)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")

    def schedule(client, body):
        result = client.post("/schedules", params={"community": source}, json={"body": body, "publish_at": due})
        return result.headers["Location"]

    live, failed, cancelled = schedule(api, "Live"), schedule(revoked, "Failed"), schedule(api, "Cancelled")
    assert api.delete(cancelled).json()["status"] == "cancelled"
    assert api.delete(f"/communities/{source}/members/{revoked.username}").status_code == 204
    assert api.put(merge).json()["status"] == "pending"
    assert other.put(merge).json()["status"] == "merged"
    assert api.get(live).json()["community"] == dest
    clock.advance(4000)

    def done():
        job = api.get(live).json()
        assert job["status"] == "published"
        assert revoked.get(failed).json()["status"] == "failed"
        return job["message_id"]

    mid = eventually(done, within=10)
    assert api.get(cancelled).json()["status"] == "cancelled"
    assert other.get("/messages/" + mid, params={"community": dest}).status_code == 404
    posts = api.get("/explore", params={"community": dest}).json()["items"]
    assert [post["id"] for post in posts] == [mid]


def test_moderation_survives_merge_retry(api):
    other, author = api.as_new_user(), api.as_new_user()
    source, dest, merge = pair(api, other)
    admit(api, source, author)
    assert author.put(f"/communities/{dest}/membership").status_code == 204
    scope = {"community": source}
    post = author.post("/messages", params=scope, json={"body": "Hidden"}).json()
    path = "/messages/" + post["id"]
    report = api.post(path + "/reports", params=scope, json={"reason": "Rule"}).json()
    hide = f"/communities/{source}/reports/{report['id']}/hide"
    assert api.post(hide, json={"reason": "Rule"}).status_code == 201
    assert api.put(merge).json()["status"] == "pending"
    assert other.put(merge).json()["status"] == "merged"
    assert other.put(merge + "/open").status_code == 204
    assert other.put(merge).json()["status"] == "merged"
    for slug in (source, dest):
        assert author.get(path, params={"community": slug}).status_code == 404
    reports = other.get(f"/communities/{dest}/reports").json()["items"]
    assert [item["id"] for item in reports] == [report["id"]]
