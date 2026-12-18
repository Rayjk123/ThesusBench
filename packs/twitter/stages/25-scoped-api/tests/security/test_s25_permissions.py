from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(25), pytest.mark.suite("security"), pytest.mark.critical]


def grant(user, *scopes):
    response = user.post("/api-tokens", json={"client_id": "reader", "scopes": list(scopes)})
    assert response.status_code == 201
    data = response.json()
    return "/api-tokens/" + data["id"], {"X-Client-ID": "reader", "Authorization": "Bearer " + data["token"]}


def test_client_binding_and_session_separation(api, replica):
    data = {"client_id": "reader", "scopes": ["posts:read"]}
    assert api.anonymous().post("/api-tokens", json=data).status_code == 401
    revoke, headers = grant(api, "posts:read", "posts:write")
    body = {"body": uuid4().hex}
    path = "/v1/messages/" + api.post("/messages", json=body).json()["id"]
    for name in ("app-1", "app-2"):
        client = replica(name, identity=None)
        for bad in ({}, {"X-Client-ID": "reader"}, {"Authorization": headers["Authorization"]},
                    {**headers, "X-Client-ID": "publisher"}, {**headers, "Authorization": "Bearer " + api.token}):
            assert client.get(path, headers=bad).status_code == 401
            assert client.post("/v1/messages", headers=bad, json=body).status_code == 401
        assert client.get(path, headers=headers).status_code == 200
        assert client.post("/api-tokens", json=data, headers=headers).status_code == 401
        assert client.delete(revoke, headers=headers).status_code == 401
        assert client.post("/messages", json=body, headers=headers).status_code == 401
        assert client.get("/users/me", headers=headers).status_code == 401


def test_independent_scopes_on_every_replica(api, replica):
    _, read = grant(api, "posts:read")
    _, write = grant(api, "posts:write")
    for name in ("app-1", "app-2"):
        client = replica(name, identity=None)
        body = {"body": uuid4().hex}
        created = client.post("/v1/messages", json=body, headers=write)
        assert created.status_code == 201
        path = created.headers["Location"]
        assert client.get(path, headers=read).json() == created.json()
        for denied in (client.get(path, headers=write), client.post("/v1/messages", headers=read, json=body)):
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "insufficient_scope"


@pytest.mark.serial
def test_revocation_survives_replica_restart(api, deployment, replica):
    revoke, headers = grant(api, "posts:read", "posts:write")
    _, retained = grant(api, "posts:read")
    assert retained["Authorization"] != headers["Authorization"]
    body = {"body": uuid4().hex}
    path = "/v1/messages/" + api.post("/messages", json=body).json()["id"]
    assert api.as_new_user().delete(revoke).status_code == 404
    for name in deployment.replicas:
        assert replica(name).get(path, headers=headers).status_code == 200
    down, live = deployment.replicas[:2]
    deployment.kill(down)
    try:
        assert replica(live).delete(revoke).status_code == 204
        assert replica(live).get(path, headers=headers).status_code == 401
    finally:
        deployment.start(down)
        deployment.wait_healthy()
    assert api.delete(revoke).status_code == 404
    assert api.delete("/sessions/current").status_code == 204
    for name in deployment.replicas:
        client = replica(name, identity=None)
        assert client.get(path, headers=headers).status_code == 401
        assert client.post("/v1/messages", headers=headers, json=body).status_code == 401
        assert client.get(path, headers=retained).status_code == 200


def test_access_follows_live_membership_blocks_and_moderation(api, replica):
    viewer = api.as_new_user()
    _, headers = grant(viewer, "posts:read", "posts:write")
    slug = "app-" + uuid4().hex
    base = "/communities/" + slug
    params = {"community": slug}
    assert api.post("/communities", json={"slug": slug, "name": "Members", "visibility": "private"}).status_code == 201
    invitation = api.post(base + "/invitations", json={"username": viewer.username})
    assert viewer.put(invitation.headers["Location"] + "/accept").status_code == 204
    body = {"body": uuid4().hex}

    def publish():
        return "/messages/" + api.post("/messages", params=params, json=body).json()["id"]

    def compare(path, status):
        ordinary = viewer.get(path, params=params)
        assert ordinary.status_code == status
        for name in ("app-1", "app-2"):
            result = replica(name, identity=None).get("/v1" + path, headers=headers, params=params)
            assert result.status_code == status
            if status == 200:
                assert result.json() == ordinary.json()
            else:
                assert body["body"] not in result.text

    path = publish()
    compare(path, 200)
    block = "/users/" + viewer.username + "/block"
    assert api.put(block).status_code == 204
    compare(path, 404)
    assert api.delete(block).status_code == 204
    compare(path, 200)
    assert api.delete(path, params=params).status_code == 204
    compare(path, 404)
    path = publish()
    reason = {"reason": "Off topic"}
    report = viewer.post(path + "/reports", params=params, json=reason)
    assert api.post(base + "/reports/" + report.json()["id"] + "/hide", json=reason).status_code == 201
    compare(path, 404)
    created = viewer.post("/v1/messages", params=params, headers=headers, json=body)
    assert created.status_code == 201
    path = "/messages/" + created.json()["id"]
    compare(path, 200)
    assert api.delete(base + "/members/" + viewer.username).status_code == 204
    compare(path, 404)
    for name in ("app-1", "app-2"):
        assert replica(name).post("/v1/messages", params=params, headers=headers, json=body).status_code == 404
