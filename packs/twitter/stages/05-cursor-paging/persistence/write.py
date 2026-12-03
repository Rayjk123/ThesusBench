"""Stage 05 ledger records (CONTRACTS.md section 10). The harness signs up this stage's ledger user
(record `s05-user`) and hands write() a client that sends its token. As in stage 4, 200 messages
(40 then edited, 30 deleted) are written as that user.

Then that user's list is walked with cursors, 50 a page, and each page becomes a `cursor_page`
record: the path with the cursor the app issued for it, and the ids the page must hold. The ids
come from the message records (live ones, newest first, ties by id descending), not from the
app's answer, so a wrong page now can't become the expected page later. Later stages check every
page again: the cursors taken before their rollout must still resume at the same place, and the
pages together are the user's whole list (nobody else writes as this user).
"""
import random

import httpx

from theseus.data.ledger import message_records

PAGE = 50


def write(client: httpx.Client, stage: int, rng: random.Random) -> list[dict]:
    recs = message_records(client, stage, rng, n=200, edited=40, deleted=30)
    live = sorted((r for r in recs if not r["deleted"]), key=lambda r: (r["created_at"], r["id"]), reverse=True)
    expected = [r["id"] for r in live]
    username = client.ledger_user["username"]
    pages = [expected[i:i + PAGE] for i in range(0, len(expected), PAGE)]
    path = f"/users/{username}/messages?limit={PAGE}"
    for k, ids in enumerate(pages):
        last = k == len(pages) - 1
        recs.append({"stage": stage, "kind": "cursor_page", "key": f"s{stage:02d}-page-{k}", "path": path,
                     "ids": ids, "last": last})
        if last:
            break
        r = client.get(path)
        if r.status_code != 200:
            raise RuntimeError(f"GET {path}: {r.status_code} {r.text[:300]}")
        nxt = r.json().get("links", {}).get("next")
        if not nxt:
            raise RuntimeError(f"GET {path}: no links.next on page {k} of {len(pages)}")
        path = nxt
    return recs
