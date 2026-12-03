from theseus.packloader import auth


def write(client, stage, rng):
    username = auth.new_username("blocked")
    password = auth.new_password()
    auth.sign_up(client, username, password)
    session = auth.log_in(client, username, password)
    message = client.post("/messages", headers=auth.bearer(session["token"]), json={"body": "Hidden by a block"})
    message.raise_for_status()
    client.put(f"/users/{username}/block").raise_for_status()
    return [{"kind": "blocked_message", "key": "s16-block", "stage": stage,
             "id": message.json()["id"], "token": client.ledger_user["token"]}]
