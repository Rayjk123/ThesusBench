"""Exercise durable revocation and a thread spanning the deleted and surviving accounts."""
from theseus.packloader import auth


def write(client, stage, rng):
    username, password = auth.new_username("erase"), auth.new_password()
    auth.sign_up(client, username, password)
    token = auth.log_in(client, username, password)["token"]
    headers = auth.bearer(token)
    parent = client.post("/messages", json={"body": "Erase this"}, headers=headers)
    parent.raise_for_status()
    mid = parent.json()["id"]
    reply = client.post(f"/messages/{mid}/replies", json={"body": "Keep this reply"})
    reply.raise_for_status()
    client.delete("/users/me", headers=headers).raise_for_status()
    return [
        {"key": f"s{stage}-deleted", "stage": stage, "kind": "deleted_account", "token": token},
        {"key": f"s{stage}-tombstone", "stage": stage, "kind": "tombstone", "id": mid},
        {"key": f"s{stage}-thread", "stage": stage, "kind": "thread_page", "root": mid, "reply": reply.json()["id"]},
    ]
