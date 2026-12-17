from uuid import uuid4

from theseus.packloader import auth


def write(client, stage, rng):
    slug = "ledger-" + uuid4().hex
    client.post("/communities", json={"slug": slug, "name": "Community persistence"}).raise_for_status()
    username, password = auth.new_username("scoped"), auth.new_password()
    auth.sign_up(client, username, password)
    session = auth.log_in(client, username, password)
    headers = auth.bearer(session["token"])
    client.put(f"/communities/{slug}/membership", headers=headers).raise_for_status()
    scope = {"community": slug}
    first = client.post("/messages", json={"body": "The first scoped post"}, headers=headers, params=scope)
    first.raise_for_status()
    mid = first.json()["id"]
    client.put(f"/messages/{mid}/bookmark", params=scope).raise_for_status()
    client.post("/messages", json={"body": "The second scoped post"}, params=scope).raise_for_status()
    page = client.get("/explore", params={"community": slug, "limit": 1})
    page.raise_for_status()
    records = [
        ("community_metadata", {"slug": slug, "owner": client.ledger_user["username"]}),
        ("community_cursor", {"slug": slug, "id": mid, "path": page.json()["links"]["next"]}),
        ("community_message", {"slug": slug, "id": mid, "body": first.json()["body"], "author": username}),
        ("community_hidden_message", {"id": mid}),
        ("community_bookmark", {"slug": slug, "id": mid, "token": client.ledger_user["token"]}),
    ]
    return [{**record, "kind": kind, "stage": stage, "key": f"s{stage}-{kind}"} for kind, record in records]
