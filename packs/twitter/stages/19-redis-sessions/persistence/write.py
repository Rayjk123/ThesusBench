import random

import httpx

from theseus.data.ledger import message_records
from theseus.packloader import auth


def write(client: httpx.Client, stage: int, rng: random.Random) -> list[dict]:
    recs = message_records(client, stage, rng, n=8, edited=2, deleted=1)
    with httpx.Client(base_url=client.base_url, timeout=30) as anon:   # no ledger-user token
        username, password = auth.new_username(f"m{stage:02d}"), auth.new_password()
        user = auth.sign_up(anon, username, password)
        live = auth.log_in(anon, username, password)
        revoked = auth.log_in(anon, username, password)
        r = anon.delete("/sessions/current", headers=auth.bearer(revoked["token"]))
        if r.status_code != 204:
            raise RuntimeError(f"DELETE /sessions/current: {r.status_code} {r.text[:200]}")
    base = {"stage": stage, "kind": "session", "username": username, "user_id": user["id"]}
    recs.append({**base, "key": f"s{stage:02d}-session-live", "token": live["token"], "revoked": False})
    recs.append({**base, "key": f"s{stage:02d}-session-revoked", "token": revoked["token"], "revoked": True})
    return recs
