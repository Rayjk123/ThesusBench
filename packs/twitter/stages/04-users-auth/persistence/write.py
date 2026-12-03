"""Stage 04 ledger records (CONTRACTS.md section 10). The harness signs up this stage's ledger user
(record `s04-user`, theseus.data.ledger.ledger_user) and hands write() a client that sends its
token, so the 200 messages below (40 then edited, 30 deleted) are written as that user, and
each record names it in `author`.

On top of that, a second user with two sessions, one of them logged out: later stages check the
live token still works and the revoked one never comes back.
"""
import random

import httpx

from theseus.data.ledger import message_records
from theseus.packloader import auth


def write(client: httpx.Client, stage: int, rng: random.Random) -> list[dict]:
    recs = message_records(client, stage, rng, n=200, edited=40, deleted=30)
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
