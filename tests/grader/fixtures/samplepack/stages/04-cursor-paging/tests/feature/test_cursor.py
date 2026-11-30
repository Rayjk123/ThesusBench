import pytest

pytestmark = pytest.mark.stage(4)


@pytest.mark.needs_empty
def test_cursor_walk(api, unique):
    made = [api.post("/messages", json={"body": unique(str(i))}).json() for i in range(5)]
    seen, params = [], {"limit": 2}
    while True:
        page = api.get("/messages", params=params).json()
        seen += page["items"]
        if page["next"] is None:
            break
        params = {"limit": 2, "cursor": page["next"]}
    assert [m["id"] for m in seen] == [m["id"] for m in reversed(made)]
