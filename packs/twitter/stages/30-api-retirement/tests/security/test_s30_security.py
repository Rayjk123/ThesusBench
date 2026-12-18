import pytest

pytestmark = [pytest.mark.stage(30), pytest.mark.suite("security"), pytest.mark.serial,
              pytest.mark.needs_empty, pytest.mark.critical]


def test_retirement_aliases(api, replica, cutover, integrations):
    expected = None
    for name in ("app-1", "app-2"):
        client = replica(name)
        for method, suffix in [
            ("GET", ""), ("DELETE", ""), ("PATCH", ""), ("GET", "/replies"), ("POST", "/replies"),
            ("GET", "/likes"), ("PUT", "/likes"), ("DELETE", "/likes"), ("PUT", "/bookmark"),
            ("DELETE", "/bookmark"), ("GET", "/edits"), ("POST", "/reports"),
        ]:
            for mid in ("1", "9223372036854775807"):
                result = client.request(method, f"/messages/{mid}{suffix}", follow_redirects=False)
                assert result.status_code == 410 and "Location" not in result.headers
                error = result.json()["error"]
                assert error["code"] == "gone" and "/v1/messages" in error["message"] and "ULID" in error["message"]
                expected = expected or result.json()
                assert result.json() == expected
        anonymous = replica(name, identity=None)
        for path in ("/v1/messages/1", "/messages/1?community=unknown"):
            result = anonymous.get(path)
            assert result.status_code == 410 and result.json() == expected
        path = "/v1/messages/" + cutover["id"]
        assert anonymous.get(path).status_code == 401
        assert anonymous.get(path, headers=integrations["reader"]).json() == cutover
        blocked = anonymous.post("/v1/messages", headers=integrations["reader"], json={"body": "forbidden"})
        assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "insufficient_scope"
