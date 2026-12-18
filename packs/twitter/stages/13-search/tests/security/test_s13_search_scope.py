from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(13), pytest.mark.suite("security"), pytest.mark.critical]


def test_search_cursor_only_resumes_its_normalized_filters(api, replica):
    word, tag = uuid4().hex, uuid4().hex
    message_ids = []
    for _ in range(2):
        post = api.post("/messages", json={"body": f"{word} #{tag}"})
        assert post.status_code == 201, post.text
        message_ids.append(post.json()["id"])

    first = api.anonymous().get("/search", params={"q": word, "tag": tag, "limit": 1})
    assert first.status_code == 200, first.text
    cursor = first.json()["next_cursor"]
    assert cursor

    reader = replica("app-2", identity=None)
    same = reader.get("/search", params={
        "q": f" {word.upper()} ", "tag": f" {tag.upper()} ", "limit": 1, "cursor": cursor,
    })
    assert same.status_code == 200, same.text
    assert [item["id"] for item in same.json()["items"]] == message_ids[:1]

    for filters in ({"q": word, "tag": uuid4().hex}, {"q": uuid4().hex, "tag": tag}):
        response = reader.get("/search", params={**filters, "cursor": cursor})
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "invalid_cursor"
