"""Stage 01 ledger records (CONTRACTS.md section 10): 300 messages through the API,
60 of them then edited and 40 deleted. Deterministic given rng; ids and created_at come from
the server. Records must hold under every later stage's expect.py.
"""
import random

import httpx

from theseus.data.ledger import message_records


def write(client: httpx.Client, stage: int, rng: random.Random) -> list[dict]:
    return message_records(client, stage, rng, n=300, edited=60, deleted=40)
