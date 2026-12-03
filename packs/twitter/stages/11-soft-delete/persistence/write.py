def write(client, stage, rng):
    root = client.post("/messages", json={"body": "Root to become a tombstone"})
    root.raise_for_status()
    mid = root.json()["id"]
    reply = client.post(f"/messages/{mid}/replies", json={"body": "Reply to a tombstone"})
    reply.raise_for_status()
    client.delete(f"/messages/{mid}").raise_for_status()
    return [
        {"kind": "thread_page", "key": "s11-thread", "stage": stage, "root": mid, "reply": reply.json()["id"]},
        {"kind": "tombstone", "key": "s11-root", "stage": stage, "id": mid},
    ]
