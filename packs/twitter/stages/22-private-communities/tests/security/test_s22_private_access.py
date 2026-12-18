from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(22), pytest.mark.suite("security"), pytest.mark.critical]


def test_private_access_indistinguishable_from_missing(api, replica):
    outsider = api.as_new_user()
    slug = "private-" + uuid4().hex
    community = f"/communities/{slug}"
    secret = uuid4().hex
    creation = api.post("/communities", json={"slug": slug, "name": "Private", "visibility": "private"})
    assert creation.status_code == 201
    assert creation.json()["visibility"] == "private"
    assert creation.headers["Location"] == community
    scoped = {"community": slug}
    message = api.post("/messages", json={"body": secret}, params=scoped)
    assert message.status_code == 201
    direct = f"/messages/{message.json()['id']}"
    assert api.get(message.headers["Location"]).json() == message.json()
    missing = "missing-" + uuid4().hex
    for name in ("app-1", "app-2"):
        for identity in (None, outsider.identity):
            reader = replica(name, identity=identity)
            private_meta = reader.get(community)
            assert private_meta.status_code == 404
            assert private_meta.json() == reader.get(f"/communities/{missing}").json()
            for path, extra in (
                (direct, {}), (direct + "/replies", {}), (direct + "/edits", {}),
                (direct + "/likes", {}), ("/explore", {}), ("/feed", {}),
                ("/feed", {"order": "chronological"}), ("/bookmarks", {}),
                ("/notifications", {}), ("/search", {"q": secret}),
                (f"/users/{api.username}/messages", {}),
                ("/messages/9223372036854775807", {}),
            ):
                denied = reader.get(path, params={**scoped, **extra}, follow_redirects=False)
                not_found = reader.get(path, params={"community": missing, **extra}, follow_redirects=False)
                assert denied.status_code == not_found.status_code == 404, (path, denied.text)
                assert denied.json() == not_found.json(), path
                assert "Location" not in denied.headers, path

    assert outsider.put(f"{community}/membership").status_code == 404
    assert outsider.get(direct).status_code == 404
    for method, suffix, body in (
        ("PATCH", "", {"body": "not allowed"}), ("DELETE", "", None),
        ("POST", "/replies", {"body": "not allowed"}), ("PUT", "/likes", None),
        ("PUT", "/bookmark", None),
    ):
        kwargs = {"json": body} if body is not None else {}
        denied = outsider.request(method, direct + suffix, params=scoped, **kwargs)
        assert denied.status_code == 404, (method, suffix, denied.text)


def test_visibility_change_and_revocation_apply_to_live_cursors(api, replica):
    member = api.as_new_user()
    former = api.as_new_user()
    slug = "convert-" + uuid4().hex
    community = f"/communities/{slug}"
    scoped = {"community": slug}
    created = api.post("/communities", json={"slug": slug, "name": "Converting"})
    assert created.status_code == 201
    assert created.json()["visibility"] == "public"
    assert api.anonymous().get(community).status_code == 200
    assert member.put(f"{community}/membership").status_code == 204
    assert former.put(f"{community}/membership").status_code == 204
    assert former.delete(f"{community}/membership").status_code == 204
    assert former.put(f"/users/{api.username}/follow").status_code == 204
    assert member.put(f"/users/{api.username}/follow").status_code == 204
    messages = [api.post("/messages", params=scoped, json={"body": uuid4().hex}) for _ in range(2)]
    assert all(message.status_code == 201 for message in messages)
    older, newer = [message.json()["id"] for message in messages]
    direct = f"/messages/{older}"
    for viewer in (former, member):
        membership = f"{community}/membership"
        assert viewer.put(membership).status_code == 204
        assert viewer.put(direct + "/bookmark", params=scoped).status_code == 204
        assert viewer.put(f"/messages/{newer}/bookmark", params=scoped).status_code == 204
    assert former.delete(f"{community}/membership").status_code == 204

    def links(viewer):
        saved = []
        for path in ("/explore", "/feed", "/bookmarks"):
            first = viewer.get(path, params={**scoped, "limit": 1})
            assert first.status_code == 200, first.text
            assert len(first.json()["items"]) == 1
            saved.append(first.json()["links"]["next"])
        assert all(saved)
        return saved

    former_links, member_links = links(former), links(member)
    assert member.patch(community, json={"visibility": "private"}).status_code == 403
    assert api.patch(community, json={"visibility": "private"}).json()["visibility"] == "private"

    for name in ("app-1", "app-2"):
        allowed = replica(name, identity=member.identity)
        denied = replica(name, identity=former.identity)
        for link in member_links:
            assert allowed.get(link).status_code == 200
        for link in former_links:
            assert denied.get(link).status_code == 404
        assert denied.get(direct, params=scoped).status_code == 404
    assert api.delete(f"{community}/members/{member.username}").status_code == 204
    for name in ("app-1", "app-2"):
        denied = replica(name, identity=member.identity)
        for link in member_links:
            assert denied.get(link).status_code == 404
        assert denied.get(direct + "/likes", params=scoped).status_code == 404
    assert api.get(direct, params=scoped).status_code == 200
