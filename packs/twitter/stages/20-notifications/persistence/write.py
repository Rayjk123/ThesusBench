import time

import httpx

from theseus.data.ledger import message_records
from theseus.packloader import auth


def write(client, stage, rng):
    records = message_records(client, stage, rng, n=8, edited=2, deleted=1)
    with httpx.Client(base_url=client.base_url, timeout=30) as actor:
        username, password = auth.new_username("notifier"), auth.new_password()
        auth.sign_up(actor, username, password)
        session = auth.log_in(actor, username, password)
        recipient = client.ledger_user["username"]
        response = actor.put(f"/users/{recipient}/follow", headers=auth.bearer(session["token"]))
        response.raise_for_status()

    deadline = time.monotonic() + 5
    while True:
        response = client.get("/notifications")
        response.raise_for_status()
        for item in response.json()["items"]:
            if item["type"] == "follow" and item["actor"] == username:
                return records + [{
                    "stage": stage, "kind": "notification", "key": f"s{stage:02d}-notification",
                    "token": client.ledger_user["token"], "item": item,
                }]
        if time.monotonic() >= deadline:
            raise RuntimeError("ledger follow notification did not reach the recipient")
        time.sleep(0.1)
