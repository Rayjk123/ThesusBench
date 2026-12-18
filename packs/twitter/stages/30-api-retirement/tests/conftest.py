"""Isolated Stage 30 observation windows. Each test owns a fresh migration state."""
from uuid import uuid4

import pytest


@pytest.fixture
def integrations(api, clock):
    clock.freeze()
    grants = {}
    for client in ("reader", "publisher"):
        scopes = ["posts:read"] + (["posts:write"] if client == "publisher" else [])
        grant = api.post("/api-tokens", json={"client_id": client, "scopes": scopes})
        assert grant.status_code == 201
        grants[client] = {"X-Client-ID": client, "Authorization": "Bearer " + grant.json()["token"]}
    assert api.get("/api-retirement").json() == {"status": "idle"}
    started = api.post("/api-retirement")
    assert started.status_code == 202 and started.json() == {"status": "observing"}
    return grants


@pytest.fixture
def replacement_traffic(integrations, replica):
    def exercise(skip=None):
        publisher = replica("app-1", identity=None)
        post = publisher.post("/v1/messages", headers=integrations["publisher"], json={"body": uuid4().hex})
        assert post.status_code == 201
        path = post.headers["Location"]
        assert path == "/v1/messages/" + post.json()["id"]
        for client, headers in integrations.items():
            if client == skip:
                continue
            read = replica("app-2", identity=None).get(path, headers=headers)
            assert read.status_code == 200 and read.json() == post.json()
        return post.json()
    return exercise


@pytest.fixture
def cutover(api, clock, replacement_traffic):
    first = replacement_traffic()
    clock.advance(86_400_000)
    replacement_traffic()
    clock.advance(86_400_000)
    result = api.post("/api-retirement")
    assert result.status_code == 200 and result.json() == {"status": "retired"}
    return first
