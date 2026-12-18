from uuid import UUID, uuid4

import pytest

pytestmark = [pytest.mark.stage(25), pytest.mark.suite("feature")]


def test_grant_validation_and_canonical_links(api, replica):
    for name in ("app-1", "app-2"):
        assert replica(name).get("/healthz").headers["X-Twitter-Scoped-API"] == "1"
    data = {"client_id": "publisher", "scopes": ["posts:write", "posts:read"]}
    for bad in [{}, {"client_id": "unknown", "scopes": ["posts:read"]},
                *[dict(data, scopes=value) for value in ([], ["posts:delete"], ["posts:read"] * 2, "posts:read")]]:
        response = api.post("/api-tokens", json=bad)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "validation_failed"
    extra = api.post("/api-tokens", json=dict(data, user_id=1))
    assert extra.status_code == 400 and extra.json()["error"]["code"] == "unknown_field"
    result = api.post("/api-tokens", json=data)
    assert result.status_code == 201
    assert "no-store" in result.headers["Cache-Control"]
    grant = result.json()
    assert str(UUID(grant["id"])) == grant["id"]
    assert grant["client_id"] == data["client_id"] and grant["scopes"] == data["scopes"]
    headers = {"Authorization": "Bearer " + grant["token"], "X-Client-ID": grant["client_id"]}
    client = api.anonymous()
    assert client.get("/v1/messages/1", headers=headers).status_code == 404
    assert client.post("/v1/messages", json={"body": ""}, headers=headers).status_code == 400
    slug = "app-" + uuid4().hex
    assert api.post("/communities", json={"slug": slug, "name": "Apps"}).status_code == 201
    for query in ("", "?community=" + slug):
        body = uuid4().hex
        result = client.post("/v1/messages" + query, headers=headers, json={"body": body})
        assert result.status_code == 201
        post = result.json()
        assert post["author"]["username"] == api.username and post["body"] == body
        path = "/messages/" + post["id"] + query
        assert result.headers["Location"] == "/v1" + path
        assert client.get("/v1" + path, headers=headers).json() == api.get(path).json() == post
