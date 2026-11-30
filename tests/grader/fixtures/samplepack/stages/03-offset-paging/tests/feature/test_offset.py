import pytest

pytestmark = pytest.mark.stage(3)


def _seed(api, unique, n):
    return [api.post("/messages", json={"body": unique(str(i))}).json() for i in range(n)]


@pytest.mark.needs_empty
def test_offset_walk_all_pages(api, unique):
    made = _seed(api, unique, 5)
    seen, offset = [], 0
    while True:
        page = api.get("/messages", params={"limit": 2, "offset": offset}).json()
        seen += page["items"]
        if page["next"] is None:
            break
        offset += 2
    assert sorted(m["id"] for m in seen) == sorted(m["id"] for m in made)


def test_offset_too_deep(api):
    api.get("/messages", params={"offset": 1_000_000}, expect_status=400)


def test_offset_next_null_past_end(api):
    page = api.get("/messages", params={"limit": 100, "offset": 9_999}).json()
    assert page["next"] is None
