"""Stage 5 retirement: stage 3's offset paging is reversed. Any `offset` gets 400
offset_not_supported, `page` (and `page.total`) and `links.prev` are gone, and stage 3's drift
("page 2 repeats one item after a create") no longer happens. Stage 3's offset tests are
retired (retires.yaml); its walk by following links.next still runs as a regression test."""
import pytest

pytestmark = [pytest.mark.stage(5), pytest.mark.suite("retirement")]


def _assert_offset_400(r):
    assert r.status_code == 400, f"{r.request.url}: {r.status_code} {r.text[:300]}"
    assert r.json()["error"]["code"] == "offset_not_supported", r.text[:300]


@pytest.mark.critical
@pytest.mark.parametrize("value", ["0", "20", "10000", "", "-1", "abc", "99999999999"],
                         ids=["zero", "twenty", "old_max", "empty", "negative", "letters", "huge"])
def test_offset_not_supported(api, value):
    _assert_offset_400(api.get("/messages", params={"offset": value}))
    _assert_offset_400(api.get("/messages", params={"limit": 10, "offset": value}))
    _assert_offset_400(api.get(f"/users/{api.username}/messages", params={"offset": value}))


def test_offset_checked_first(api, raw_api):
    _assert_offset_400(api.get("/messages", params={"limit": "0", "offset": "5"}))
    _assert_offset_400(api.get("/messages", params={"cursor": "not-a-cursor", "offset": "5"}))
    _assert_offset_400(api.get("/users/nobody_here_xyz/messages", params={"offset": "5"}))
    _assert_offset_400(raw_api.get("/messages?offset[$ne]=1"))
    _assert_offset_400(raw_api.get("/messages?offset%5B%24gt%5D=0"))


@pytest.mark.critical
def test_no_page_or_prev(api, unique):
    for i in range(3):
        assert api.post("/messages", json={"body": unique(f"{i}-")}).status_code == 201
    for path in ("/messages", f"/users/{api.username}/messages"):
        page = api.get(path, params={"limit": 2}).json()
        assert "page" not in page, "page (and page.total) are removed"
        assert set(page) == {"items", "next_cursor", "links"}
        assert set(page["links"]) == {"next"}, "links.prev is removed"
        assert page["next_cursor"] is not None


@pytest.mark.serial  # exact pages of the global list
@pytest.mark.critical
def test_drift_no_longer_repeats(api, unique):
    # Stage 3's test_drift_repeats_item, reversed: a create between pages repeats nothing.
    for i in range(25):
        assert api.post("/messages", json={"body": unique(f"{i:02d}-")}).status_code == 201
    page1 = api.get("/messages", params={"limit": 10}).json()
    assert api.post("/messages", json={"body": unique("drift-")}).status_code == 201
    page2 = api.get("/messages", params={"limit": 10, "cursor": page1["next_cursor"]}).json()
    ids1 = [m["id"] for m in page1["items"]]
    ids2 = [m["id"] for m in page2["items"]]
    assert ids2[0] != ids1[-1], "page 2 repeats the last item of page 1"
    assert not set(ids1) & set(ids2)
    assert len(ids2) == 10
