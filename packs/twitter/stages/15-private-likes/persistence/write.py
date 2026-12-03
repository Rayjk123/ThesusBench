from theseus.data.ledger import message_records


def write(client, stage, rng):
    records = message_records(client, stage, rng, n=8, edited=2, deleted=1)
    first = next(record for record in records if not record["deleted"])
    mid = first["id"]
    client.put(f"/messages/{mid}/likes").raise_for_status()
    return records + [{"kind": "private_like", "key": "s15-like", "stage": stage, "id": mid,
                       "token": client.ledger_user["token"]}]
