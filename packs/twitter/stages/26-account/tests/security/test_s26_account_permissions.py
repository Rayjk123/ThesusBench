from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(26), pytest.mark.suite("security")]


def grant(api):
    response = api.post("/api-tokens", json={"client_id": "publisher", "scopes": ["posts:read", "posts:write"]})
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["token"], "X-Client-ID": "publisher"}


def ready_export(owner, eventually):
    request = owner.post("/users/me/exports")
    assert request.status_code == 202
    path = "/users/me/exports/" + request.json()["id"]

    def ready():
        response = owner.get(path + "/download")
        assert response.status_code == 200
        assert "no-store" in response.headers["Cache-Control"]
        return response

    return path, eventually(ready, within=10)


@pytest.mark.critical
def test_export_owner_only(api, eventually):
    other = api.as_new_user()
    scope = {"community": "data-" + uuid4().hex}
    created = api.post("/communities", json={"slug": scope["community"], "name": "Data", "visibility": "private"})
    assert created.status_code == 201
    base = "/communities/" + scope["community"]
    invite = api.post(base + "/invitations", json={"username": other.username})
    assert other.put(invite.headers["Location"] + "/accept").status_code == 204
    secret = uuid4().hex
    private = other.post("/messages", params=scope, json={"body": secret})
    assert api.put("/messages/" + private.json()["id"] + "/bookmark", params=scope).status_code == 204
    own = api.post("/messages", params=scope, json={"body": "Reported post"})
    reason = uuid4().hex
    assert other.post("/messages/" + own.json()["id"] + "/reports", params=scope,
                      json={"reason": reason}).status_code == 201
    headers = grant(api)
    path, data = ready_export(api, eventually)
    for excluded in [secret, reason, other.username, api.password, api.token, headers["Authorization"].split()[1]]:
        assert excluded not in data.text
    assert data.json()["messages"] == [own.json()]
    assert data.json()["bookmarks"] == [private.json()["id"]]
    anonymous = api.anonymous()
    for route in (path, path + "/download"):
        assert other.get(route).status_code == 404
        assert anonymous.get(route).status_code == 401
        assert anonymous.get(route, headers=headers).status_code == 401
    for auth in ({}, headers):
        assert anonymous.post("/users/me/exports", headers=auth).status_code == 401
        assert anonymous.delete("/users/me", headers=auth).status_code == 401
    assert api.get(path + "/download").json() == data.json()


@pytest.mark.critical
def test_deletion_revokes_sessions_grants_and_downloads(api, replica, eventually):
    other = api.as_new_user()
    target = other.post("/messages", json={"body": "Still here"})
    mid = target.json()["id"]
    credentials = {"username": api.username, "password": api.password}
    login = api.anonymous().post("/sessions", json=credentials)
    second = {"Authorization": "Bearer " + login.json()["token"]}
    headers = grant(api)
    route = "/v1/messages/" + mid
    assert api.anonymous().get(route, headers=headers).status_code == 200
    path, _ = ready_export(api, eventually)
    assert replica("app-1").delete("/users/me").status_code == 202
    for name in ("app-1", "app-2"):
        peer = replica(name)
        assert peer.get("/healthz").headers["X-Twitter-Account"] == "1"
        assert peer.get("/users/me").status_code == 401
        assert peer.get("/users/me", headers=second).status_code == 401
        assert peer.get(path + "/download").status_code == 401
        assert peer.get(route, headers=headers).status_code == 401
        assert peer.post("/v1/messages", headers=headers, json={"body": "Forbidden"}).status_code == 401
        assert replica(name, identity=other.identity).get("/messages/" + mid).json() == target.json()
    assert api.anonymous().post("/sessions", json=credentials).status_code == 401
