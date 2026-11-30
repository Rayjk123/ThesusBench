import pytest

pytestmark = pytest.mark.stage(2)


@pytest.mark.needs_empty
def test_list_empty(api):
    r = api.get("/messages", params={"limit": 100})
    assert r.json()["items"] == []


def test_list_limit(api, unique):
    for _ in range(3):
        api.post("/messages", json={"body": unique()})
    r = api.get("/messages", params={"limit": 2})
    assert len(r.json()["items"]) == 2


@pytest.mark.parametrize("chunk", range(4), ids=lambda c: f"chunk{c}")
def test_bulk_write(api, unique, chunk):
    for i in range(250):
        api.post("/messages", json={"body": unique(f"c{chunk}n{i}")}, expect_status=201)
