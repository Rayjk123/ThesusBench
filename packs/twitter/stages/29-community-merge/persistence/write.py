"""Resolve an imported message through its original link after subsequent deploys."""
from uuid import uuid4

from theseus.packloader import auth


def write(client, stage, rng):
    username, password = auth.new_username("merge"), auth.new_password()
    auth.sign_up(client, username, password)
    headers = auth.bearer(auth.log_in(client, username, password)["token"])
    source, destination = uuid4().hex, uuid4().hex
    for slug, actor in [(source, {}), (destination, headers)]:
        client.post("/communities", json={"slug": slug, "name": "Merge ledger"}, headers=actor).raise_for_status()
    route = f"/communities/{source}/merges/{destination}"
    client.put(route).raise_for_status()
    message = client.post("/messages", json={"body": "Merged"}, params={"community": source})
    message.raise_for_status()
    client.put(route, headers=headers).raise_for_status()
    return [{"key": f"s{stage}-merged", "kind": "merged_post", "stage": stage,
             "source": source, "destination": destination, "id": message.json()["id"]}]
