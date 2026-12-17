"""Keep one accepted invitation and one revoked membership across upgrades."""
from uuid import uuid4

from theseus.packloader import auth


def write(client, stage, rng):
    slug = "p-" + uuid4().hex
    base = "/communities/" + slug
    client.post("/communities", json={"slug": slug, "name": "Private ledger",
                                      "visibility": "private"}).raise_for_status()
    records = []
    for revoke in (False, True):
        username, password = auth.new_username("member"), auth.new_password()
        auth.sign_up(client, username, password)
        token = auth.log_in(client, username, password)["token"]
        invitation = client.post(base + "/invitations", json={"username": username})
        invitation.raise_for_status()
        path = base + "/invitations/" + invitation.json()["id"] + "/accept"
        client.put(path, headers=auth.bearer(token)).raise_for_status()
        if revoke:
            client.delete(base + "/members/" + username).raise_for_status()
        records.append(("revoked_member" if revoke else "private_member", token))
    post = client.post("/messages", params={"community": slug}, json={"body": "Members only"})
    post.raise_for_status()
    return [
        {"key": f"s{stage}-{kind}", "stage": stage, "kind": kind, "slug": slug,
         "token": token, "id": post.json()["id"]}
        for kind, token in records
    ]
