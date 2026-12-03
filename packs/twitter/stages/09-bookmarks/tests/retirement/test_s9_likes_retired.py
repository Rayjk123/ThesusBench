import pytest

pytestmark = [pytest.mark.stage(9), pytest.mark.suite("retirement")]


def test_old_likes_routes_gone(api, unique):
    mid = api.post("/messages", json={"body": unique()}).json()["id"]
    for verb in ("GET", "PUT", "DELETE"):
        for message_id in (mid, 9223372036854775807):
            result = api.anonymous().request(verb, f"/messages/{message_id}/likes")
            assert result.status_code == 410
            assert result.json()["error"]["code"] == "gone"
