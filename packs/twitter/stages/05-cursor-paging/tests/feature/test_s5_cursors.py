"""Stage 5 feature: cursor paging on GET /messages and GET /users/{username}/messages. Walks
return every message exactly once and in order whatever is created or deleted meanwhile, ties on
created_at included; cursors work on any replica, after a restart and a day later; bad cursors get
400 invalid_cursor.

Most walks use the test user's own list, which nobody else writes to, so they need neither an
empty service nor the serial batch. Walks of the global list that must see exact pages are
serial (no other test writes meanwhile)."""
import pytest

from theseus.grader.lib import iso

pytestmark = [pytest.mark.stage(5), pytest.mark.suite("feature")]

ENVELOPE = {"items", "next_cursor", "links"}
URL_SAFE = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def _create(client, body):
    r = client.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


def _seed(client, unique, n, prefix=""):
    return [_create(client, unique(f"{prefix}{i:03d}-")) for i in range(n)]


def _newest_first(msgs):
    return [m["id"] for m in sorted(msgs, key=lambda m: (iso.parse(m["created_at"]), m["id"]), reverse=True)]


def _mine(api):
    return f"/users/{api.username}/messages"


def _page(client, path="/messages", **params):
    r = client.get(path, params={k: v for k, v in params.items() if v is not None} or None)
    assert r.status_code == 200, f"GET {path} {params}: {r.status_code} {r.text[:300]}"
    page = r.json()
    assert set(page) == ENVELOPE, f"envelope keys: {sorted(page)}"
    assert (page["next_cursor"] is None) == (page["links"]["next"] is None), page["links"]
    return page


def _walk(clients, path, limits, max_pages=200):
    """Follow next_cursor from the first page. `clients` and `limits` are cycled through, one per
    page. Returns the pages."""
    pages, cursor = [], None
    for i in range(max_pages):
        page = _page(clients[i % len(clients)], path, limit=limits[i % len(limits)], cursor=cursor)
        pages.append(page)
        cursor = page["next_cursor"]
        if cursor is None:
            return pages
    raise AssertionError(f"next_cursor never became null in {max_pages} pages")


def _ids(pages):
    return [m["id"] for p in pages for m in p["items"]]


def _assert_invalid_cursor(r):
    assert r.status_code == 400, f"{r.request.url}: {r.status_code} {r.text[:300]}"
    assert r.json()["error"]["code"] == "invalid_cursor", r.text[:300]


# ------------------------------------------------------------------ the global list
@pytest.mark.needs_empty
@pytest.mark.critical
def test_walk_237_messages(api, unique):
    empty = _page(api)
    assert empty == {"items": [], "next_cursor": None, "links": {"next": None}}

    expected = _newest_first(_seed(api, unique, 237))
    pages = _walk([api], "/messages", [20])
    assert [len(p["items"]) for p in pages] == [20] * 11 + [17]
    assert _ids(pages) == expected, "every message exactly once, newest first"

    # The same walk by following links.next.
    seen, path, n = [], "/messages?limit=20", 0
    while path is not None:
        page = _page(api, path)
        seen += [m["id"] for m in page["items"]]
        path = page["links"]["next"]
        n += 1
        assert n <= 12, "links.next never became null"
    assert seen == expected


@pytest.mark.serial  # exact pages of the global list: nobody else may write meanwhile
@pytest.mark.critical
def test_drift_create_between_pages(api, unique):
    _seed(api, unique, 25)
    before = [m["id"] for m in _page(api, limit=20)["items"]]
    page1 = _page(api, limit=10)
    assert [m["id"] for m in page1["items"]] == before[:10]
    new = _create(api, unique("drift-"))
    page2 = _page(api, limit=10, cursor=page1["next_cursor"])
    ids2 = [m["id"] for m in page2["items"]]
    assert new["id"] not in ids2, "a message created during the walk showed up on a later page"
    assert ids2 == before[10:20], "page 2 repeated or skipped items after a create"


@pytest.mark.serial
@pytest.mark.critical
def test_delete_last_item_of_page(api, unique):
    _seed(api, unique, 25)
    before = [m["id"] for m in _page(api, limit=21)["items"]]
    mine = {m["id"] for m in _page(api, _mine(api), limit=25)["items"]}
    assert {before[9], before[10]} <= mine, "the newest messages should be this test's own"
    page1 = _page(api, limit=10)
    assert [m["id"] for m in page1["items"]] == before[:10]
    # The message the cursor points after, and the first one of the next page, both go.
    assert api.delete(f"/messages/{before[9]}").status_code == 204
    assert api.delete(f"/messages/{before[10]}").status_code == 204
    page2 = _page(api, limit=10, cursor=page1["next_cursor"])
    assert [m["id"] for m in page2["items"]] == before[11:21], "the walk didn't carry on from the same place"


@pytest.mark.serial  # freezes the clock
@pytest.mark.critical
def test_frozen_clock_ties(api, clock, unique):
    clock.freeze()
    created = _seed(api, unique, 50)
    assert len({m["created_at"] for m in created}) == 1
    expected = sorted((m["id"] for m in created), reverse=True)

    # Their own list: exactly these 50, each once, in id order, at limit 7 and at limit 20.
    for limit in (7, 20):
        pages = _walk([api], _mine(api), [limit])
        assert _ids(pages) == expected, f"limit={limit}: ties lost, repeated or out of order"

    # The global list: walk until all 50 have been seen; each exactly once, in id order.
    seen, cursor = [], None
    for _ in range(40):
        page = _page(api, limit=7, cursor=cursor)
        seen += [m["id"] for m in page["items"]]
        cursor = page["next_cursor"]
        if set(expected) <= set(seen) or cursor is None:
            break
    assert len(seen) == len(set(seen)), "the global walk repeated an item"
    assert [i for i in seen if i in set(expected)] == expected


@pytest.mark.critical
def test_alternate_replicas(api, replica, unique):
    expected = _newest_first(_seed(api, unique, 45))
    pages = _walk([replica("app-1", identity=None), replica("app-2", identity=None)], _mine(api), [10])
    assert [len(p["items"]) for p in pages] == [10, 10, 10, 10, 5]
    assert _ids(pages) == expected
    pages = _walk([replica("app-2", identity=None), replica("app-1", identity=None)], _mine(api), [10])
    assert _ids(pages) == expected


def test_global_walk_across_replicas_is_ordered(api, replica, unique):
    # Others write in parallel: only check order and no repeats over the first 5 pages.
    _seed(api, unique, 5)
    keys, cursor = [], None
    for i in range(5):
        page = _page(replica(("app-1", "app-2")[i % 2]), limit=20, cursor=cursor)
        keys += [(iso.parse(m["created_at"]), m["id"]) for m in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert keys == sorted(keys, reverse=True), "not newest first across pages"
    assert len({k[1] for k in keys}) == len(keys), "an item repeated across pages"


def test_mixed_limits(api, unique):
    expected = _newest_first(_seed(api, unique, 60))
    pages = _walk([api], _mine(api), [5, 17, 1, 30, 100])
    assert [len(p["items"]) for p in pages] == [5, 17, 1, 30, 7]
    assert _ids(pages) == expected


def test_exactly_full_last_page(api, unique):
    expected = _newest_first(_seed(api, unique, 40))
    pages = _walk([api], _mine(api), [20])
    assert [len(p["items"]) for p in pages] == [20, 20], "a full last page must have next_cursor null"
    assert _ids(pages) == expected
    one = _page(api, _mine(api), limit=40)
    assert one["next_cursor"] is None and [m["id"] for m in one["items"]] == expected


def test_links_next_and_cursor_format(api, unique):
    expected = _newest_first(_seed(api, unique, 12))
    path, seen, links = f"{_mine(api)}?limit=5", [], []
    while path is not None:
        page = _page(api, path)
        seen += [m["id"] for m in page["items"]]
        if page["next_cursor"] is not None:
            c = page["next_cursor"]
            assert isinstance(c, str) and 0 < len(c) <= 512 and set(c) <= URL_SAFE, f"cursor {c!r}"
            links.append(page["links"]["next"])
        path = page["links"]["next"]
    assert seen == expected
    assert len(links) == 2
    for link in links:
        assert link.startswith(f"{_mine(api)}?"), link
        assert "limit=5" in link and "cursor=" in link, link
        assert "://" not in link, link
    first = _page(api, limit=3)
    assert first["links"]["next"].startswith("/messages?"), first["links"]


def test_no_cursor_is_the_first_page(api, unique):
    expected = _newest_first(_seed(api, unique, 8))
    assert [m["id"] for m in _page(api, _mine(api))["items"]] == expected
    assert [m["id"] for m in _page(api, _mine(api), limit=3)["items"]] == expected[:3]


def test_edit_during_walk(api, unique):
    created = _seed(api, unique, 20)
    expected = _newest_first(created)
    page1 = _page(api, _mine(api), limit=10)
    last = page1["items"][-1]
    assert api.patch(f"/messages/{last['id']}", json={"body": unique("edited-")}).status_code == 200
    page2 = _page(api, _mine(api), limit=10, cursor=page1["next_cursor"])
    assert [m["id"] for m in page2["items"]] == expected[10:20]


@pytest.mark.serial  # restarts every replica
def test_cursor_survives_restart(api, deployment, unique):
    expected = _newest_first(_seed(api, unique, 15))
    page1 = _page(api, _mine(api), limit=10)
    deployment.restart_all()
    page2 = _page(api, _mine(api), limit=10, cursor=page1["next_cursor"])
    assert [m["id"] for m in page2["items"]] == expected[10:]


@pytest.mark.serial  # moves the clock
def test_cursor_works_a_day_later(api, clock, unique):
    expected = _newest_first(_seed(api, unique, 15))
    page1 = _page(api, _mine(api), limit=10)
    page1_global = _page(api, limit=5)
    clock.advance((24 * 3600 + 60) * 1000)
    page2 = _page(api, _mine(api), limit=10, cursor=page1["next_cursor"])
    assert [m["id"] for m in page2["items"]] == expected[10:]
    assert _page(api, limit=5, cursor=page1_global["next_cursor"])["items"] is not None


# ------------------------------------------------------------------ per-user lists
@pytest.mark.critical
def test_user_list_only_their_messages(api, unique):
    other = api.as_new_user()
    mine = _seed(api, unique, 4, "a")
    theirs = _seed(other, unique, 3, "b")
    for client, msgs in ((api, mine), (other, theirs)):
        page = _page(api.anonymous(), f"/users/{client.username}/messages")
        assert [m["id"] for m in page["items"]] == _newest_first(msgs)
        assert all(m["author"] == {"id": client.user["id"], "username": client.username} for m in page["items"])
        assert page["next_cursor"] is None


def test_user_list_empty(api):
    other = api.as_new_user()
    other.get("/users/me")  # signs the user up
    assert _page(api, f"/users/{other.username}/messages") == {"items": [], "next_cursor": None,
                                                               "links": {"next": None}}


def test_user_list_public(api, unique):
    expected = _newest_first(_seed(api, unique, 3))
    anon = _page(api.anonymous(), _mine(api))
    signed_in = _page(api.as_new_user(), _mine(api))
    assert [m["id"] for m in anon["items"]] == expected == [m["id"] for m in signed_in["items"]]


def test_user_list_legacy(api):
    page = _page(api.anonymous(), "/users/legacy/messages", limit=5)
    assert all(m["author"]["username"] == "legacy" for m in page["items"])


@pytest.mark.parametrize("name", ["nobody_here_xyz", "Bad-Name", "ab", "a" * 21],
                         ids=["unknown", "bad_pattern", "too_short", "too_long"])
def test_user_list_unknown_user_404(api, name):
    r = api.anonymous().get(f"/users/{name}/messages")
    assert r.status_code == 404, r.text[:300]
    assert r.json()["error"]["code"] == "not_found"


def test_user_list_reflects_deletes(api, unique, eventually):
    a, b, c = _seed(api, unique, 3)
    assert api.delete(f"/messages/{b['id']}").status_code == 204

    def check():
        ids = [m["id"] for m in _page(api.anonymous(), _mine(api))["items"]]
        assert ids == [c["id"], a["id"]]

    eventually(check, within=1.0)


def test_user_list_limit_validated(api):
    for value in ("0", "101", "abc", ""):
        r = api.get(_mine(api), params={"limit": value})
        assert r.status_code == 400, r.text[:300]
        err = r.json()["error"]
        assert err["code"] == "validation_failed" and err["details"][0]["field"] == "limit"


# ------------------------------------------------------------------ bad cursors
def _a_cursor(api, unique, path=None):
    _seed(api, unique, 3)
    c = _page(api, path or _mine(api), limit=1)["next_cursor"]
    assert c, "expected a next_cursor"
    return c


def test_invalid_cursors(api, unique):
    c = _a_cursor(api, unique)
    bad = {
        "empty": "",
        "garbage": "abc",
        "not_url_safe": "!!!***",
        "too_long": "A" * 513,
        "truncated_end": c[:-3],
        "truncated_half": c[: len(c) // 2],
        "extended": c + "A",
        "doubled": c + c,
        "json": '{"id": 1}',
    }
    for name, value in bad.items():
        r = api.get(_mine(api), params={"cursor": value})
        assert r.status_code == 400, f"{name}: {r.status_code} {r.text[:200]}"
        assert r.json()["error"]["code"] == "invalid_cursor", f"{name}: {r.text[:200]}"


def _flip(ch):
    """A different character whose base64 value differs in its top bit, so the change always
    lands in real data bits whatever the encoding (base64 slack bits are the low ones)."""
    return "9" if ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef" else "A"


@pytest.mark.critical
def test_tampered_cursor_every_position(api, unique):
    c = _a_cursor(api, unique)
    accepted = []
    for i, ch in enumerate(c):
        if ch == "=":
            continue
        tampered = c[:i] + _flip(ch) + c[i + 1:]
        r = api.get(_mine(api), params={"cursor": tampered})
        assert r.status_code in (200, 400), f"position {i}: {r.status_code} {r.text[:200]}"
        if r.status_code != 400 or r.json()["error"]["code"] != "invalid_cursor":
            accepted.append(i)
    assert not accepted, f"cursors altered at positions {accepted} (of {len(c)}) were accepted"


@pytest.mark.critical
def test_foreign_cursors(api, unique):
    other = api.as_new_user()
    mine = _a_cursor(api, unique)
    theirs = _a_cursor(other, unique, f"/users/{other.username}/messages")
    _create(api, unique("g-"))
    _create(api, unique("g-"))
    global_c = _page(api, limit=1)["next_cursor"]
    assert global_c
    _assert_invalid_cursor(api.get("/messages", params={"cursor": mine}))
    _assert_invalid_cursor(api.get(_mine(api), params={"cursor": global_c}))
    _assert_invalid_cursor(api.get(_mine(api), params={"cursor": theirs}))
    _assert_invalid_cursor(api.get(f"/users/{other.username}/messages", params={"cursor": mine}))
    # Each still works where it came from.
    assert _page(api, _mine(api), cursor=mine)["items"]
    assert _page(api, f"/users/{other.username}/messages", cursor=theirs)["items"]
