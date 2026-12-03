import re

import pytest

pytestmark = [pytest.mark.stage(14), pytest.mark.suite("feature")]
ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")


def test_canonical_ids_and_parents(api, replica, unique):
    response = api.post("/messages", json={"body": unique()})
    assert response.status_code == 201
    parent = response.json()["id"]
    assert ULID.fullmatch(parent)
    assert response.headers["Location"] == f"/messages/{parent}"
    reply = api.post(f"/messages/{parent}/replies", json={"body": unique()}).json()
    assert ULID.fullmatch(reply["id"])
    assert reply["parent_id"] == parent
    assert reply["id"] != parent
    assert replica("app-2").get(f"/messages/{reply['id']}").json() == reply


def test_missing_legacy_id_does_not_redirect(api):
    response = api.get("/messages/9223372036854775807", follow_redirects=False)
    assert response.status_code == 404
    assert "Location" not in response.headers
