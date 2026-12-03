def write(client, stage, rng):
    root = client.post("/messages", json={"body": "Root across releases"})
    root.raise_for_status()
    mid = root.json()["id"]
    reply = client.post(f"/messages/{mid}/replies", json={"body": "Reply across releases"})
    reply.raise_for_status()
    return [{"kind": "thread_page", "key": "s10-thread", "stage": stage, "root": mid,
             "reply": reply.json()["id"]}]
