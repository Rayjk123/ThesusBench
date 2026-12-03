from theseus.data.ledger import message_records


def write(client, stage, rng):
    records = message_records(client, stage, rng, n=8, edited=2, deleted=1)
    ids = [record["id"] for record in records if not record["deleted"]]
    for mid in ids:
        request = client.put(f"/messages/{mid}/bookmark")
        if request.status_code != 204:
            raise RuntimeError(f"Could not record bookmark: HTTP {request.status_code}")
    return records + [{"kind": "bookmarked_messages", "key": "s09-bookmarks", "stage": stage,
                       "ids": ids, "token": client.ledger_user["token"]}]
