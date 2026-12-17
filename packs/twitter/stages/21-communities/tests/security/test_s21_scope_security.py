from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(21), pytest.mark.suite("security"), pytest.mark.critical]


def test_wrong_scope_never_resolves_and_nonmembers_cannot_write(api):
    stranger = api.as_new_user()
    a, b = ["scope-" + uuid4().hex for _ in range(2)]
    for slug in (a, b):
        assert api.post("/communities", json={"slug": slug, "name": "Scope"}).status_code == 201
    params = {"community": a}
    r = api.post("/messages", json={"body": "Scoped post"}, params=params)
    assert r.status_code == 201, r.text
    mid = r.json()["id"]
    message = f"/messages/{mid}"
    for scope in ({}, {"community": b}):
        for method, suffix, body in (
            ("GET", "", None), ("GET", "/replies", None), ("GET", "/edits", None),
            ("GET", "/likes", None), ("PUT", "/likes", None), ("DELETE", "/likes", None),
            ("PUT", "/bookmark", None), ("DELETE", "/bookmark", None),
            ("POST", "/replies", {"body": "Cross-scope reply"}),
            ("PATCH", "", {"body": "Cross-scope edit"}), ("DELETE", "", None),
        ):
            kwargs = {"json": body} if body else {}
            result = api.request(method, message + suffix, params=scope, **kwargs)
            assert result.status_code == 404, (method, suffix, result.text)
    assert api.anonymous().get(message, params=params).status_code == 200
    assert stranger.post("/messages", params=params, json={"body": "No membership"}).status_code == 403
    assert stranger.put(message + "/likes", params=params).status_code == 403
    assert stranger.put(message + "/bookmark", params=params).status_code == 403
    assert stranger.post(message + "/replies", params=params, json={"body": "No membership"}).status_code == 403
    membership = f"/communities/{a}/membership"
    assert api.anonymous().put(membership).status_code == 401
    assert api.delete(membership).status_code == 403
    assert stranger.put(membership, json={"user_id": 1}).status_code == 400
    assert stranger.put(membership).status_code == 204
    assert stranger.put(f"/users/{api.username}/block").status_code == 204
    assert stranger.get(message, params=params).status_code == 404
    assert stranger.put(message + "/likes", params=params).status_code == 404
    assert stranger.get("/explore", params=params).json()["items"] == []


def test_community_parameter_is_strict(api):
    for query in ("community=", "community=UPPER", "community=one&community=two", "community%5Bx%5D=one"):
        result = api.get(f"/explore?{query}")
        assert result.status_code == 400, result.text
    assert api.get("/explore?community=missing-" + uuid4().hex).status_code == 404
