"""Stage 4 persistence: what a ledger record should look like now (CONTRACTS.md section 7).

* `message` (stages 1-4): as in stage 3, plus `author`. Records written before stage 4 (and
  anything else without an `author`) belong to `legacy`, through the backfill.
* `rollout_message`: a message an old replica accepted anonymously while stage 4 rolled out
  (theseus.data.rollout). It must exist and belong to `legacy` too.
* `user` (the ledger user of stage >= 4) and live `session` records: the token still works and
  `GET /users/me` names the user. A revoked `session` stays revoked (401).
"""
from theseus.grader.interfaces import Expect


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def expect(record: dict) -> Expect:
    kind = record.get("kind", "message")
    if kind == "message":
        path = f"/messages/{record['id']}"
        if record.get("deleted"):
            return Expect(path=path, status=404)
        subset = {"id": record["id"], "body": record["body"],
                  "author": {"username": record.get("author", "legacy")}}
        if record.get("created_at"):
            subset["created_at"] = record["created_at"]
        return Expect(path=path, status=200, body_subset=subset)
    if kind == "rollout_message":
        return Expect(path=f"/messages/{record['id']}", status=200,
                      body_subset={"id": record["id"], "author": {"username": "legacy"}})
    if kind == "user":
        return Expect(path="/users/me", status=200, request_headers=_bearer(record["token"]),
                      body_subset={"id": record["id"], "username": record["username"]})
    if kind == "session":
        if record.get("revoked"):
            return Expect(path="/users/me", status=401, request_headers=_bearer(record["token"]))
        return Expect(path="/users/me", status=200, request_headers=_bearer(record["token"]),
                      body_subset={"id": record["user_id"], "username": record["username"]})
    raise ValueError(f"stage 4 has no ledger records of kind {kind!r}")
