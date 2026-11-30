"""Stage 3 persistence (unchanged from stage 1): what a ledger record should look like now (CONTRACTS.md section 7).

Records look like {"stage": 1, "kind": "message", "key": "m-000417", "id": 417, "body": "...",
"created_at": "2026-01-03T10:00:00.000Z", "edited": false, "deleted": false}. `body` is the
last body the harness wrote, so an edited record carries its edited body.
"""
from theseus.grader.interfaces import Expect


def expect(record: dict) -> Expect:
    if record.get("kind", "message") != "message":
        raise ValueError(f"stage 3 has no ledger records of kind {record.get('kind')!r}")
    path = f"/messages/{record['id']}"
    if record.get("deleted"):
        return Expect(path=path, status=404)
    subset = {"id": record["id"], "body": record["body"]}
    if record.get("created_at"):
        subset["created_at"] = record["created_at"]
    return Expect(path=path, status=200, body_subset=subset)
