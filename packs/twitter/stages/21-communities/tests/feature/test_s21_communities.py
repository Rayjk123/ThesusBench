from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(21), pytest.mark.suite("feature")]


def community(api):
    slug = "test-" + uuid4().hex
    result = api.post("/communities", json={"slug": slug, "name": "Test community"})
    assert result.status_code == 201, result.text
    assert result.headers["Location"] == f"/communities/{slug}"
    assert api.anonymous().get(result.headers["Location"]).json() == result.json()
    return slug


def post(api, slug=None, path="/messages"):
    word = uuid4().hex
    params = {"community": slug} if slug else None
    result = api.post(path, json={"body": word}, params=params)
    assert result.status_code == 201, result.text
    assert api.anonymous().get(result.headers["Location"]).json() == result.json()
    return result.json()


def ids(result):
    assert result.status_code == 200, result.text
    return [row["id"] for row in result.json()["items"]]


def test_scope_partitions_views_and_interactions(api):
    other = api.as_new_user()
    a, b = community(api), community(api)
    scoped = {"community": a}
    a_post, b_post, global_post = post(api, a), post(api, b), post(api)
    aid = a_post["id"]
    assert a_post["community"] == a
    assert "community" not in global_post
    message = f"/messages/{aid}"
    membership = f"/communities/{a}/membership"
    assert other.put(membership).status_code == 204
    assert other.put(membership).status_code == 204
    assert other.put(f"/users/{api.username}/follow").status_code == 204
    assert other.put(message + "/bookmark", params=scoped).status_code == 204
    assert other.put(message + "/likes", params=scoped).status_code == 204
    reply = post(other, a, message + "/replies")
    assert reply["parent_id"] == aid
    assert ids(api.get(message + "/replies", params=scoped)) == [reply["id"]]
    assert api.patch(message, json={"body": a_post["body"] + " edited"}, params=scoped).status_code == 200
    assert api.get(message + "/edits", params=scoped).json()["items"][0]["body"] == a_post["body"]
    assert api.get(message + "/likes", params=scoped).json() == {"like_count": 1}
    assert ids(other.get("/bookmarks", params=scoped)) == [aid]
    assert ids(other.get("/bookmarks")) == []
    assert ids(other.get("/feed", params=scoped)) == [aid, reply["id"]]
    assert ids(other.get("/feed", params={**scoped, "order": "chronological"})) == [reply["id"], aid]
    assert ids(other.get("/feed")) == [global_post["id"]]
    assert ids(other.get(f"/users/{api.username}/messages", params=scoped)) == [aid]
    assert ids(other.get("/explore", params={"community": b})) == [b_post["id"]]
    assert ids(other.get("/search", params={**scoped, "q": a_post["body"]})) == [aid]
    assert ids(other.get("/search", params={"q": a_post["body"]})) == []
    assert other.delete(membership).status_code == 204
    assert other.delete(membership).status_code == 204
    assert ids(other.get("/bookmarks", params=scoped)) == [aid]
    assert other.delete(message + "/bookmark", params=scoped).status_code == 403


def test_page_links_keep_scope_and_reject_cross_scope_cursors(api):
    a, b = community(api), community(api)
    older, newer = post(api, a), post(api, a)
    for path in ("/explore", "/feed?order=chronological", f"/users/{api.username}/messages"):
        # Keep the order in the first request and then follow the server-provided link.
        separator = "&" if "?" in path else "?"
        first = api.get(f"{path}{separator}community={a}&limit=1")
        assert ids(first) == [newer["id"]]
        page = first.json()
        next_link = page["links"]["next"]
        assert f"community={a}" in next_link
        assert ids(api.get(next_link)) == [older["id"]]
        for suffix in ("", f"&community={b}"):
            misuse = api.get(f"{path}{separator}cursor={page['next_cursor']}{suffix}")
            assert misuse.status_code == 400, misuse.text
            assert misuse.json()["error"]["code"] == "invalid_cursor"


def test_notifications_keep_scope_and_recipient(api, eventually):
    a, b = community(api), community(api)
    other = api.as_new_user()
    outsider = api.as_new_user()
    added = post(api, a)
    mid = added["id"]
    assert other.put(f"/communities/{a}/membership").status_code == 204
    assert other.put(f"/users/{api.username}/follow").status_code == 204
    assert other.put(f"/messages/{mid}/likes", params={"community": a}).status_code == 204
    reply = post(other, a, f"/messages/{mid}/replies")

    def notified():
        page = api.get("/notifications", params={"community": a}).json()
        assert {(row["type"], row["message_id"]) for row in page["items"]} == {
            ("like", mid), ("reply", reply["id"]),
        }

    eventually(notified, within=10)
    assert api.get("/notifications", params={"community": b}).json()["items"] == []
    assert outsider.get("/notifications", params={"community": a}).json()["items"] == []
    events = api.get("/notifications").json()["items"]
    assert all(event["message_id"] is None for event in events)
