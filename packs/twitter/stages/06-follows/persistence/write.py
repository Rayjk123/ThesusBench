"""Write an isolated follow and its expected feed through public endpoints."""

from theseus.packloader import auth


def checked(response, status):
    if response.status_code != status:
        raise RuntimeError(f"{response.request.method} {response.request.url.path}: {response.status_code}")
    return response


def write(client, stage, rng):
    actor = client.ledger_user
    username = auth.new_username("ledger_follow")
    password = auth.new_password()
    target = auth.sign_up(client, username, password)
    session = auth.log_in(client, username, password)
    checked(client.put(f"/users/{username}/follow"), 204)
    created = checked(client.post("/messages", json={"body": "Message before the feed rollout"},
                                  headers=auth.bearer(session["token"])), 201).json()
    # A global cursor obtained before Stage 7 must remain usable in Explore.
    head = checked(client.get("/messages", params={"limit": 1}), 200).json()
    return [
        {"stage": stage, "kind": "follow_profile", "key": "s06-follow-profile", "username": username},
        {"stage": stage, "kind": "follow_graph", "key": "s06-follow", "actor": actor["username"],
         "actor_id": actor["id"], "target": username, "target_id": target["id"]},
        {"stage": stage, "kind": "follow_feed", "key": "s06-feed", "token": actor["token"], "id": created["id"]},
        {"stage": stage, "kind": "public_cursor", "key": "s06-public-cursor", "cursor": head["next_cursor"]},
    ]
