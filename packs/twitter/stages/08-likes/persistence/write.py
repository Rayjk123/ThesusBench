from theseus.data.ledger import message_records


def write(client, stage, rng):
    records = message_records(client, stage, rng, n=8, edited=2, deleted=1)
    for record in records:
        if record["deleted"]:
            continue
        request = client.put(f"/messages/{record['id']}/likes")
        if request.status_code != 204:
            raise RuntimeError(f"Could not record like: HTTP {request.status_code}")
    return records + [
        {"kind": "retired_like", "key": f"s08-like-{record['id']}", "stage": stage, "id": record["id"],
         "token": client.ledger_user["token"]}
        for record in records if not record["deleted"]
    ]
