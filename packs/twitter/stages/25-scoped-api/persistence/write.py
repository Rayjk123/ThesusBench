"""Carry both active and revoked grants through upgrades."""
from uuid import uuid4


def write(client, stage, rng):
    body = uuid4().hex
    message = client.post("/messages", json={"body": body})
    message.raise_for_status()
    records = []
    for revoked in (False, True):
        result = client.post("/api-tokens", json={"client_id": "reader", "scopes": ["posts:read"]})
        result.raise_for_status()
        grant = result.json()
        if revoked:
            client.delete("/api-tokens/" + grant["id"]).raise_for_status()
        records.append({"key": f"s{stage}-grant-{revoked}", "stage": stage, "kind": "api_read",
                        "token": grant["token"], "revoked": revoked, "body": body, "id": message.json()["id"]})
    return records
