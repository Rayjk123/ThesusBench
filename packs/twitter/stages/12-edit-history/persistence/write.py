def write(client, stage, rng):
    before = "Original body for edit history"
    root = client.post("/messages", json={"body": before})
    root.raise_for_status()
    mid = root.json()["id"]
    client.patch(f"/messages/{mid}", json={"body": "Replacement body"}).raise_for_status()
    return [{"kind": "edit_history", "key": "s12-history", "stage": stage, "id": mid,
             "before": before, "token": client.ledger_user["token"]}]
