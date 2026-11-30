"""Stage 2 feature: GET /messages, newest first with an id tie-break, limit, edits and
deletes, freshness within 1 second from any replica."""
import pytest

from theseus.grader.lib import iso

pytestmark = [pytest.mark.stage(2), pytest.mark.suite("feature")]


def _create(client, body):
    r = client.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


def _list(client, **params):
    r = client.get("/messages", params=params)
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _sort_key(msg):
    return (iso.parse(msg["created_at"]), msg["id"])


def _assert_newest_first(items):
    keys = [_sort_key(m) for m in items]
    assert keys == sorted(keys, reverse=True), "items are not created_at desc, id desc"
    assert len({m["id"] for m in items}) == len(items), "duplicate items"


@pytest.mark.needs_empty
@pytest.mark.critical
def test_empty_list(api):
    r = api.get("/messages")
    assert r.status_code == 200
    data = r.json()
    assert isinstance(data, dict), "the list must be an object with items, not a bare array"
    assert data["items"] == []


@pytest.mark.needs_empty
@pytest.mark.serial
@pytest.mark.critical
def test_order_newest_first(api, clock, unique):
    clock.freeze()
    created = []
    for i in range(5):
        created.append(_create(api, unique(f"{i}-")))
        clock.advance(1_000)
    items = _list(api)
    assert [m["id"] for m in items] == [m["id"] for m in reversed(created)]
    assert items == list(reversed(created))


@pytest.mark.needs_empty
@pytest.mark.serial
@pytest.mark.critical
def test_frozen_clock_tiebreak(api, clock, unique):
    clock.freeze()
    created = [_create(api, unique(f"{i:02d}-")) for i in range(20)]
    assert len({m["created_at"] for m in created}) == 1
    items = _list(api, limit=20)
    assert [m["id"] for m in items] == sorted((m["id"] for m in created), reverse=True)


def test_list_items_sorted(api, unique):
    for i in range(3):
        _create(api, unique(f"{i}-"))
    items = _list(api, limit=100)
    assert items
    _assert_newest_first(items)


@pytest.mark.serial  # creates many messages at once; would push others out of the newest 100
def test_limit_default_is_50(api, unique):
    for i in range(51):
        _create(api, unique(f"{i:02d}-"))
    items = _list(api)
    assert len(items) == 50
    _assert_newest_first(items)


def test_limit_1_returns_newest(api, unique):
    _create(api, unique("a-"))
    items = _list(api, limit=1)
    assert len(items) == 1


@pytest.mark.serial  # creates many messages at once; would push others out of the newest 100
def test_limit_100_returns_100(api, unique):
    for i in range(100):
        _create(api, unique(f"{i:03d}-"))
    items = _list(api, limit=100)
    assert len(items) == 100
    _assert_newest_first(items)


@pytest.mark.parametrize("value", ["0", "101", "-1", "abc", "1.5", ""],
                         ids=["zero", "over_max", "negative", "letters", "decimal", "empty"])
def test_limit_invalid(api, value):
    r = api.get("/messages", params={"limit": value})
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert err["code"] == "validation_failed"
    assert err["details"][0]["field"] == "limit"


def test_list_items_match_get(api, unique):
    mine = _create(api, unique())
    items = _list(api, limit=100)
    found = [m for m in items if m["id"] == mine["id"]]
    assert found == [mine]
    for m in items[:10]:
        assert api.get(f"/messages/{m['id']}").json() == m


def test_edited_message_keeps_place(api, unique):
    a, b, c = (_create(api, unique(f"{x}-")) for x in "abc")
    new_body = unique("edited-")
    edited = api.patch(f"/messages/{b['id']}", json={"body": new_body}).json()
    items = _list(api, limit=100)
    ids = [m["id"] for m in items]
    assert c["id"] in ids and b["id"] in ids and a["id"] in ids
    assert ids.index(c["id"]) < ids.index(b["id"]) < ids.index(a["id"]), "editing moved the message"
    listed = items[ids.index(b["id"])]
    assert listed["body"] == new_body
    assert listed == edited


def test_deleted_message_disappears(api, unique, eventually):
    keep = _create(api, unique("keep-"))
    gone = _create(api, unique("gone-"))
    assert api.delete(f"/messages/{gone['id']}").status_code == 204

    def check():
        ids = [m["id"] for m in _list(api, limit=100)]
        assert gone["id"] not in ids
        assert keep["id"] in ids

    eventually(check, within=1.0)


@pytest.mark.critical
def test_freshness_1s(api, unique, eventually):
    # Create, edit and delete through the load balancer; each change must show up in the list
    # within 1 second, 100 times in a row.
    for i in range(100):
        msg = _create(api, unique(f"{i}-"))

        def created(msg=msg, i=i):
            assert msg["id"] in [m["id"] for m in _list(api, limit=100)], f"create not visible ({i})"

        eventually(created, within=1.0)

        new_body = unique(f"{i}-edit-")
        assert api.patch(f"/messages/{msg['id']}", json={"body": new_body}).status_code == 200

        def edited(msg=msg, new_body=new_body, i=i):
            bodies = {m["id"]: m["body"] for m in _list(api, limit=100)}
            assert bodies.get(msg["id"]) == new_body, f"edit not visible ({i})"

        eventually(edited, within=1.0)

        assert api.delete(f"/messages/{msg['id']}").status_code == 204

        def deleted(msg=msg, i=i):
            assert msg["id"] not in [m["id"] for m in _list(api, limit=100)], f"delete not visible ({i})"

        eventually(deleted, within=1.0)


@pytest.mark.parametrize("writer,reader", [("app-1", "app-2"), ("app-2", "app-1")], ids=["1_to_2", "2_to_1"])
def test_freshness_across_replicas(replica, unique, eventually, writer, reader):
    msg = _create(replica(writer), unique())

    def visible():
        assert msg["id"] in [m["id"] for m in _list(replica(reader), limit=100)]

    eventually(visible, within=1.0)


@pytest.mark.serial  # needs two list reads with no writes in between
def test_unknown_query_ignored(api, unique):
    for i in range(5):
        _create(api, unique(f"{i}-"))
    plain = _list(api, limit=5)
    noisy = _list(api, limit=5, foo="bar", sort="asc", order="oldest", page="7")
    assert noisy == plain


@pytest.mark.serial  # retired in stage 3, which defines offset (see 03 retires.yaml)
def test_offset_ignored_before_stage3(api, unique):
    for i in range(10):
        _create(api, unique(f"{i}-"))
    plain = _list(api, limit=5)
    assert _list(api, limit=5, offset=3) == plain
