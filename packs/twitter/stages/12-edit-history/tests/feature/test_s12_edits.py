import pytest

pytestmark = [pytest.mark.stage(12), pytest.mark.suite("feature")]


def post(api, body):
    response = api.post("/messages", json={"body": body})
    assert response.status_code == 201, response.text
    return f"/messages/{response.json()['id']}"


@pytest.mark.serial
def test_edit_window_boundary(api, clock, unique):
    clock.freeze()
    path = post(api, unique())
    clock.advance(300_000)
    body = unique()
    assert api.patch(path, json={"body": body}).status_code == 200
    clock.advance(1)
    late = api.patch(path, json={"body": unique()})
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "edit_window_closed"
    assert api.get(path).json()["body"] == body


def test_history_pagination_and_noop(api, unique):
    first, second = unique(), unique()
    path = post(api, first)
    history = path + "/edits"
    assert api.get(history).json()["items"] == []
    for _ in range(2):
        assert api.patch(path, json={"body": second}).status_code == 200
    page = api.get(history, params={"limit": 1}).json()
    assert [item["body"] for item in page["items"]] == [second]
    assert page["items"][0]["edited_at"]
    assert page["next_cursor"]
    tail = api.get(page["links"]["next"]).json()
    assert [item["body"] for item in tail["items"]] == [first]
    assert tail["next_cursor"] is None
    assert api.delete(path).status_code == 204
    assert api.get(history).status_code == 404
