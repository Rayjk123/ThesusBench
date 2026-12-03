from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(13), pytest.mark.suite("feature")]


def post(api, body):
    response = api.post("/messages", json={"body": body})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def ids(response):
    assert response.status_code == 200, response.text
    return [row["id"] for row in response.json()["items"]]


def test_exact_tag_and_terms(api):
    tag, word = uuid4().hex, uuid4().hex
    first = post(api, f"#{tag.upper()} {word.upper()}")
    second = post(api, f"({tag}) {word} #{tag}")
    post(api, f"#{tag} without the term")
    post(api, f"#{tag}extra {word}")
    post(api, f"prefix#{tag} {word}")
    response = api.anonymous().get("/search", params={"q": word, "tag": tag, "limit": 1})
    assert ids(response) == [second]
    cursor = response.json()["next_cursor"]
    assert ids(api.get(response.json()["links"]["next"])) == [first]
    wrong = api.get("/search", params={"q": word, "tag": tag + "x", "cursor": cursor})
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "invalid_cursor"


def test_search_reflects_edits_and_deletes(api, replica):
    previous, new = uuid4().hex, uuid4().hex
    mid = post(api, previous)
    path = f"/messages/{mid}"
    assert ids(api.get("/search", params={"q": previous})) == [mid]
    assert api.patch(path, json={"body": new}).status_code == 200
    for node in ("app-1", "app-2"):
        reader = replica(node, identity=None)
        assert ids(reader.get("/search", params={"q": previous})) == []
        assert ids(reader.get("/search", params={"q": new})) == [mid]
    assert api.delete(path).status_code == 204
    assert ids(api.get("/search", params={"q": new})) == []


@pytest.mark.parametrize("params", [{}, {"tag": "#invalid"}, {"q": "a" * 121}, {"q": "   "}])
def test_search_validates_filters(api, params):
    response = api.get("/search", params=params)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_failed"
