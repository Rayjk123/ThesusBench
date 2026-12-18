"""Carry both ranked ordering versions and a chronological walk across cutover."""
from urllib.parse import urlencode

from theseus.packloader import auth


def write(client, stage, rng):
    records = []
    for prefix in ("exp", "ctl"):
        username, password = auth.new_username(prefix), auth.new_password()
        auth.sign_up(client, username, password)
        token = auth.log_in(client, username, password)["token"]
        headers = auth.bearer(token)
        root = client.post("/messages", headers=headers, json={"body": "Original"})
        root.raise_for_status()
        mid = root.json()["id"]
        reply = client.post(f"/messages/{mid}/replies", headers=headers, json={"body": "Reply"})
        reply.raise_for_status()
        for order, expected in (("ranked", reply.json()["id"]), ("chronological", mid)):
            page = client.get(f"/feed?order={order}&limit=1", headers=headers)
            page.raise_for_status()
            cursor = page.json()["next_cursor"]
            assert cursor
            records.append({
                "stage": stage, "key": f"s{stage}-{prefix}-{order}", "kind": "ranking_cursor",
                "experiment": stage == 27 and prefix == "exp" and order == "ranked",
                "token": token, "id": expected,
                "path": "/feed?" + urlencode({"order": order, "limit": 1, "cursor": cursor}),
            })
    return records
