"""Save an unresolved appeal and the corresponding suppressed post."""
from uuid import uuid4

from theseus.packloader import auth


def write(client, stage, rng):
    slug = "m-" + uuid4().hex
    base = "/communities/" + slug
    client.post("/communities", json={"slug": slug, "name": "Review ledger"}).raise_for_status()

    def member():
        username, password = auth.new_username("member"), auth.new_password()
        auth.sign_up(client, username, password)
        token = auth.log_in(client, username, password)["token"]
        client.put(base + "/membership", headers=auth.bearer(token)).raise_for_status()
        return token

    author = member()
    reporter = member()
    scope = {"community": slug}
    post = client.post("/messages", params=scope, headers=auth.bearer(author),
                       json={"body": "Awaiting a second opinion"})
    post.raise_for_status()
    mid = post.json()["id"]
    report = client.post(f"/messages/{mid}/reports", params=scope, headers=auth.bearer(reporter),
                         json={"reason": "Off topic"})
    report.raise_for_status()
    decision = client.post(base + "/reports/" + report.json()["id"] + "/hide",
                           json={"reason": "Outside the community topic"})
    decision.raise_for_status()
    appeal = client.post(base + "/decisions/" + decision.json()["id"] + "/appeal",
                         headers=auth.bearer(author), json={"reason": "Please reconsider"})
    appeal.raise_for_status()
    return [
        {"key": f"s{stage}-{kind}", "stage": stage, "kind": kind, "slug": slug,
         "token": author, "id": identifier}
        for kind, identifier in [("hidden_post", mid), ("pending_appeal", appeal.json()["id"])]
    ]
