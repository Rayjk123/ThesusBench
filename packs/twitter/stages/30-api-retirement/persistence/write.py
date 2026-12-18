"""Canonical links and delegated read-back work on both sides of retirement."""
from uuid import uuid4


def write(client, stage, rng):
    body = uuid4().hex
    grants = {}
    for name, scope in (("publisher", "posts:write"), ("reader", "posts:read")):
        response = client.post("/api-tokens", json={"client_id": name, "scopes": [scope]})
        response.raise_for_status()
        grants[name] = response.json()["token"]
    created = client.post("/v1/messages", json={"body": body},
                          headers={"X-Client-ID": "publisher", "Authorization": "Bearer " + grants["publisher"]})
    created.raise_for_status()
    mid = created.json()["id"]
    return [{"key": f"s{stage}-reader", "stage": stage, "kind": "api_read", "token": grants["reader"],
             "revoked": False, "body": body, "id": mid},
            {"key": f"s{stage}-canonical", "stage": stage, "kind": "message", "body": body,
             "id": mid, "author": created.json()["author"]["username"]}]
