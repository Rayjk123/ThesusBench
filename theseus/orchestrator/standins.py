"""TEMPORARY stand-ins for data-session steps that aren't implemented yet.

Used only when theseus.data.api raises NotImplementedError; each use is recorded in the
stage's steps.json as `fallback`. Remove once the data branch merges.
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import httpx

from theseus.data.api import RolloutResult


def write_ledger(lb: str, stage: int, ledger: Path, rng: random.Random, n: int = 60) -> int:
    """Twitter-shaped ledger writer (like packs/twitter/dev/persistence_check.py, but appends,
    with per-stage keys and a seeded RNG). Creates n messages, edits 10, deletes 10."""
    c = httpx.Client(base_url=lb, timeout=10)
    recs = []
    for i in range(n):
        tail = "".join(rng.choice("abcdefghij ☕é") for _ in range(rng.randint(0, 12)))
        body = f"ledger s{stage:02d}-m-{i:06d} {tail}"
        m = c.post("/messages", json={"body": body}).raise_for_status().json()
        recs.append({"stage": stage, "kind": "message", "key": f"s{stage:02d}-m-{i:06d}", "id": m["id"],
                     "body": m["body"], "created_at": m.get("created_at"), "edited": False, "deleted": False})
    idx = list(range(n))
    rng.shuffle(idx)
    for i in idx[:10]:
        rec = recs[i]
        rec["body"] = rec["body"] + " (edited)"
        c.patch(f"/messages/{rec['id']}", json={"body": rec["body"]}).raise_for_status()
        rec["edited"] = True
    for i in idx[10:20]:
        c.delete(f"/messages/{recs[i]['id']}").raise_for_status()
        recs[i]["deleted"] = True
    with open(ledger, "a", encoding="utf-8") as f:
        for rec in recs:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    return len(recs)


def rollout(stack: str, image: str, health_timeout_s: int = 120) -> RolloutResult:
    """Rolling deploy without background traffic."""
    from theseus.env import api as env

    t0 = time.monotonic()
    ok = env.rolling_deploy(stack, image, health_timeout_s)
    return RolloutResult(ok=ok, rolled_back=not ok, requests=0, errors=0, error_rate=0.0,
                         seconds=round(time.monotonic() - t0, 1))
