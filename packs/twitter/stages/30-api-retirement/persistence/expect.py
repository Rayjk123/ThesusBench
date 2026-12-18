"""Stage 5 persistence: what a ledger record should look like now (CONTRACTS.md section 7).

* `message` (stages 1-5): as in stage 4. Records without an `author` belong to `legacy`.
* `rollout_message` (stage 4's rollout): exists and belongs to `legacy`.
* `user` (one per stage from 4) and `session` (stage 4): the token still works, or stays revoked.
* `cursor_page` (stage 5 on): a page of the stage's ledger user's list, fetched with the cursor
  the app issued when the record was written. It must hold exactly the recorded ids, in order,
  and the last page has no next page. The pages together are the user's whole list.
"""
from dataclasses import replace

from theseus.grader.interfaces import Expect, RedirectTail


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _earlier_expect(record: dict) -> Expect:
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
    if kind == "cursor_page":
        subset: dict = {"items": [{"id": i} for i in record["ids"]]}
        if record.get("last"):
            subset["next_cursor"] = None
        return Expect(path=record["path"], status=200, body_subset=subset)

    if kind == "follow_profile":
        return Expect(path=f"/users/{record['username']}", status=200,
                      body_subset={"followers_count": 1, "following_count": 0})
    if kind == "follow_graph":
        return Expect(path=f"/users/{record['target']}/followers", status=200,
                      body_subset={"items": [{"id": record["actor_id"], "following_count": 1}]})

    if kind == "follow_feed":
        return Expect(path="/feed", status=200, request_headers=_bearer(record["token"]),
                      body_subset={"items": [{"id": record["id"]}]})
    if kind == "public_cursor":
        path = "/explore"
        if record["cursor"]:
            path += f"?cursor={record['cursor']}"
        return Expect(path=path, status=200)
    if kind == "blocked_message":
        return Expect(path=f"/messages/{record['id']}", status=404,
                      request_headers=_bearer(record["token"]))
    if kind == "private_like":
        return Expect(path=f"/messages/{record['id']}/likes", status=200,
                      request_headers=_bearer(record["token"]), body_subset={"like_count": 1})
    if kind == "retired_like":
        headers = _bearer(record["token"]) if record.get("token") else {}
        if headers:
            return Expect(path=f"/messages/{record['id']}/likes", status=200, request_headers=headers,
                          body_subset={"like_count": 0})
        return Expect(path=f"/messages/{record['id']}/likes", status=401)
    if kind == "bookmarked_messages":
        return Expect(path="/bookmarks", status=200, request_headers=_bearer(record["token"]),
                      body_subset={"items": [{"id": mid} for mid in reversed(record["ids"])]})
    if kind == "thread_page":
        return Expect(path=f"/messages/{record['root']}/replies", status=200,
                      paginated_item={"id": record["reply"], "parent_id": record["root"]})
    if kind == "tombstone":
        return Expect(path=f"/messages/{record['id']}", status=200,
                      body_subset={"id": record["id"], "body": "[deleted]", "deleted": True})
    if kind == "edit_history":
        return Expect(path=f"/messages/{record['id']}/edits", status=200,
                      request_headers=_bearer(record["token"]),
                      body_subset={"items": [{"body": record["before"]}]})
    raise ValueError(f"stage 14 has no ledger records of kind {kind!r}")

PUBLIC_ID = r"[0-7][0-9A-HJKMNP-TV-Z]{25}"


def _prior_expect(record: dict) -> Expect:
    kind = record.get("kind", "message")
    if kind == "notification":
        return Expect(path="/notifications", status=200, request_headers=_bearer(record["token"]),
                      paginated_item=record["item"])
    expected = _earlier_expect(record)

    def message_id(value):
        return RedirectTail(f"/messages/{value}", PUBLIC_ID) if type(value) is int else value

    if kind in {"message", "rollout_message", "tombstone"} and expected.status == 200:
        old_id = record["id"]
        return replace(expected, redirect_status=301 if type(old_id) is int else None,
                       body_subset={**expected.body_subset, "id": message_id(old_id)})
    if kind == "thread_page":
        return replace(expected, paginated_item={
            key: message_id(value) for key, value in expected.paginated_item.items()})
    if kind in {"cursor_page", "follow_feed", "bookmarked_messages"}:
        body = expected.body_subset
        items = [{key: message_id(value) for key, value in item.items()} for item in body["items"]]
        return replace(expected, body_subset={**body, "items": items})
    return expected


def expect(record: dict) -> Expect | None:
    if record.get("kind") == "merged_post":
        return Expect(path=f"/messages/{record['id']}?community={record['source']}", status=200,
                      body_subset={"id": record["id"], "community": record["destination"], "body": "Merged"})
    if record.get("kind") == "ranking_cursor":
        headers = _bearer(record["token"])
        if record["experiment"]:
            return Expect(path=record["path"], status=400, request_headers=headers,
                          body_subset={"error": {"code": "invalid_cursor"}})
        return Expect(path=record["path"], status=200, request_headers=headers,
                      body_subset={"items": [{"id": record["id"]}], "next_cursor": None})
    if record.get("kind") == "deleted_account":
        return Expect(path="/users/me", status=401, request_headers=_bearer(record["token"]))
    if record.get("kind") == "api_read":
        headers = {**_bearer(record["token"]), "X-Client-ID": "reader"}
        path = f"/v1/messages/{record['id']}"
        if record["revoked"]:
            return Expect(path=path, status=401, request_headers=headers)
        return Expect(path=path, status=200, request_headers=headers,
                      body_subset={"id": record["id"], "body": record["body"]})
    if record.get("kind") == "schedule":
        return Expect(path=f"/schedules/{record['id']}", status=200,
                      request_headers=_bearer(record["token"]), body_subset=record["schedule"])
    if record.get("kind") == "hidden_post":
        return Expect(path=f"/messages/{record['id']}?community={record['slug']}", status=404)
    if record.get("kind") == "pending_appeal":
        return Expect(path=f"/communities/{record['slug']}/appeals/{record['id']}", status=200,
                      request_headers=_bearer(record["token"]),
                      body_subset={"id": record["id"], "status": "pending"})
    if record.get("kind") in {"private_member", "revoked_member"}:
        path = f"/messages/{record['id']}?community={record['slug']}"
        headers = _bearer(record["token"])
        if record["kind"] == "revoked_member":
            return Expect(path=path, status=404, request_headers=headers)
        return Expect(path=path, status=200, request_headers=headers,
                      body_subset={"id": record["id"], "community": record["slug"], "body": "Members only"})
    kind = record.get("kind")
    if kind == "community_metadata":
        slug = record["slug"]
        return Expect(path=f"/communities/{slug}", status=200,
                      body_subset={"slug": slug, "name": "Community persistence", "visibility": "public",
                                   "owner": {"username": record["owner"]}})
    if kind == "community_cursor":
        return Expect(path=record["path"], status=200,
                      paginated_item={"id": record["id"], "community": record["slug"]})
    if kind == "community_message":
        return Expect(path=f"/messages/{record['id']}?community={record['slug']}", status=200,
                      body_subset={"id": record["id"], "community": record["slug"], "body": record["body"],
                                   "author": {"username": record["author"]}})
    if kind == "community_hidden_message":
        return Expect(path=f"/messages/{record['id']}", status=404)
    if kind == "community_bookmark":
        return Expect(path=f"/bookmarks?community={record['slug']}", status=200,
                      request_headers={"Authorization": f"Bearer {record['token']}"},
                      paginated_item={"id": record["id"], "community": record["slug"]})
    return _prior_expect(record)
