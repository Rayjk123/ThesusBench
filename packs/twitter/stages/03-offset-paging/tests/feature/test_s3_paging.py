"""Stage 3 feature: offset paging, page.total, links.next and links.prev, offset validation,
backward compatibility with stage 2, and the known drift of offset paging."""
from urllib.parse import parse_qs, urlsplit

import pytest

from theseus.grader.lib import iso

pytestmark = [pytest.mark.stage(3), pytest.mark.suite("feature")]


def _create(api, body):
    r = api.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


def _page(api, path="/messages", **params):
    r = api.get(path, params=params or None)
    assert r.status_code == 200, r.text
    return r.json()


def _link(link):
    """A relative link as (path, {param: int}). Parameter order doesn't matter."""
    assert isinstance(link, str), link
    parts = urlsplit(link)
    assert not parts.scheme and not parts.netloc, f"link must be relative: {link!r}"
    query = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
    return parts.path, {k: int(v) for k, v in query.items() if k in ("limit", "offset")}


def _assert_link(link, limit, offset):
    assert _link(link) == ("/messages", {"limit": limit, "offset": offset}), link


def _seed(api, unique, n):
    return [_create(api, unique(f"{i:03d}-")) for i in range(n)]


def _newest_first(created):
    return sorted(created, key=lambda m: (iso.parse(m["created_at"]), m["id"]), reverse=True)


@pytest.mark.needs_empty
@pytest.mark.critical
def test_walk_all_pages(api, unique):
    created = _seed(api, unique, 237)
    expected = [m["id"] for m in _newest_first(created)]

    # Only links.next is followed and only items are read, so this walk keeps running as a
    # regression test once stage 5 replaces offsets with cursors (page.total and links.prev are
    # checked by test_walk_back_with_prev and test_links_*).
    seen, sizes, path = [], [], "/messages?limit=20"
    while path is not None:
        page = _page(api, path)
        sizes.append(len(page["items"]))
        seen += [m["id"] for m in page["items"]]
        path = page["links"]["next"]
        assert len(sizes) <= 13, "links.next never became null"
    assert seen == expected, "every message exactly once, in order"
    assert sizes == [20] * 11 + [17]


@pytest.mark.serial  # needs a dataset nobody else is writing to
def test_walk_back_with_prev(api, unique):
    _seed(api, unique, 60)
    newest = [m["id"] for m in _page(api, limit=60)["items"]]
    assert _page(api, limit=20, offset=40)["page"]["total"] >= 60
    back, path = [], "/messages?limit=20&offset=40"
    while path is not None:
        page = _page(api, path)
        back = [m["id"] for m in page["items"]] + back
        path = page["links"]["prev"]
    assert back == newest


@pytest.mark.serial  # needs at least 45 messages and nobody deleting them meanwhile
def test_links_first_page(api, unique):
    _seed(api, unique, 45)
    page = _page(api, limit=20)
    assert page["links"]["prev"] is None
    _assert_link(page["links"]["next"], 20, 20)
    assert (page["page"]["limit"], page["page"]["offset"]) == (20, 0)

    middle = _page(api, limit=20, offset=20)
    _assert_link(middle["links"]["prev"], 20, 0)
    _assert_link(middle["links"]["next"], 20, 40)


@pytest.mark.needs_empty
@pytest.mark.critical
def test_links_last_page(api, unique):
    _seed(api, unique, 45)
    last = _page(api, limit=20, offset=40)
    assert len(last["items"]) == 5
    assert last["links"]["next"] is None
    _assert_link(last["links"]["prev"], 20, 20)
    assert last["page"] == {"limit": 20, "offset": 40, "total": 45}

    # Exactly at the boundary: offset + limit == total also has no next page.
    exact = _page(api, limit=15, offset=30)
    assert len(exact["items"]) == 15
    assert exact["links"]["next"] is None
    _assert_link(exact["links"]["prev"], 15, 15)


@pytest.mark.needs_empty
def test_links_past_the_end(api, unique):
    _seed(api, unique, 5)
    past = _page(api, limit=5, offset=12)
    assert past["items"] == []
    assert past["links"]["next"] is None
    _assert_link(past["links"]["prev"], 5, 7)
    assert past["page"] == {"limit": 5, "offset": 12, "total": 5}

    clamped = _page(api, limit=5, offset=3)
    _assert_link(clamped["links"]["prev"], 5, 0)
    assert clamped["links"]["next"] is None
    assert len(clamped["items"]) == 2

    deepest = _page(api, limit=100, offset=10_000)
    assert deepest["items"] == []
    assert deepest["links"]["next"] is None
    _assert_link(deepest["links"]["prev"], 100, 9_900)


@pytest.mark.needs_empty
def test_empty_page_envelope(api):
    page = _page(api)
    assert page["items"] == []
    assert page["page"] == {"limit": 50, "offset": 0, "total": 0}
    assert page["links"] == {"next": None, "prev": None}


def test_page_echoes_limit_and_offset(api, unique):
    _create(api, unique())
    assert _page(api)["page"]["limit"] == 50
    assert _page(api)["page"]["offset"] == 0
    p = _page(api, limit=7, offset=3)
    assert (p["page"]["limit"], p["page"]["offset"]) == (7, 3)
    assert p["page"]["total"] >= 1


@pytest.mark.serial  # needs a dataset nobody else is writing to
def test_offset_skips_in_list_order(api, unique):
    _seed(api, unique, 15)
    first = _page(api, limit=10)["items"]
    second = _page(api, limit=5, offset=5)["items"]
    assert second == first[5:10]


@pytest.mark.serial
def test_offset_repeatable(api, unique):
    _seed(api, unique, 30)
    a = _page(api, limit=10, offset=10)
    b = _page(api, limit=10, offset=10)
    assert a["items"] == b["items"]
    assert len(a["items"]) == 10


@pytest.mark.serial
@pytest.mark.critical
def test_no_offset_same_items(api, unique):
    # A stage 2 request (no offset) gives the same items as before: the newest `limit`.
    _seed(api, unique, 25)
    plain = _page(api, limit=20)
    zero = _page(api, limit=20, offset=0)
    assert plain["items"] == zero["items"]
    assert len(plain["items"]) == 20
    default = _page(api)
    assert default["items"][:20] == plain["items"]


@pytest.mark.parametrize("value", ["0", "10000"], ids=["zero", "max"])
def test_offset_bounds_accepted(api, value):
    page = _page(api, limit=1, offset=value)
    assert page["page"]["offset"] == int(value)


@pytest.mark.parametrize("value", ["-1", "1.5", "abc", "", "10001"],
                         ids=["negative", "decimal", "letters", "empty", "over_cap"])
def test_offset_invalid(api, value):
    r = api.get("/messages", params={"offset": value})
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert err["code"] == "validation_failed"
    assert err["details"][0]["field"] == "offset"


def test_limit_still_validated_with_offset(api):
    r = api.get("/messages", params={"limit": "0", "offset": "5"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "validation_failed"
    assert r.json()["error"]["details"][0]["field"] == "limit"


@pytest.mark.serial
@pytest.mark.critical
def test_total_tracks_creates_and_deletes(api, unique, eventually):
    before = _page(api, limit=1)["page"]["total"]
    created = _seed(api, unique, 3)

    def after_creates():
        assert _page(api, limit=1)["page"]["total"] == before + 3

    eventually(after_creates, within=1.0)
    for m in created[:2]:
        assert api.delete(f"/messages/{m['id']}").status_code == 204

    def after_deletes():
        assert _page(api, limit=1)["page"]["total"] == before + 1

    eventually(after_deletes, within=1.0)


@pytest.mark.needs_empty
@pytest.mark.critical
def test_drift_repeats_item(api, unique):
    _seed(api, unique, 25)
    page1 = _page(api, limit=10)["items"]
    _create(api, unique("drift-"))
    page2 = _page(api, limit=10, offset=10)["items"]
    assert page2[0] == page1[-1], "offset paging repeats one item after a create"
