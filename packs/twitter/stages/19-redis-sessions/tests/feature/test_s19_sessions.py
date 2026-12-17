import hashlib
from datetime import datetime

import pytest

pytestmark = [pytest.mark.stage(19), pytest.mark.suite("feature")]


def key_for(token):
    return "twitter:session:" + hashlib.sha256(token.encode()).hexdigest()


@pytest.mark.serial
def test_redis_is_authoritative(api, replica, services):
    token = api.token
    key = key_for(token)
    assert replica("app-1").get("/users/me").status_code == 200
    assert services.redis("EXISTS", key).strip() == "1"
    assert 0 < int(services.redis("TTL", key)) <= 30 * 24 * 60 * 60
    assert token not in services.redis("GET", key)
    assert services.redis("DEL", key).strip() == "1"
    for name in ("app-1", "app-2"):
        assert replica(name).get("/users/me").status_code == 401


@pytest.mark.serial
def test_expiration_remains_tied_to_harness_clock(api, clock, replica):
    now = "2030-01-01T00:00:00.000Z"
    clock.freeze(now)
    login = api.anonymous().post("/sessions", json={"username": api.username, "password": api.password})
    assert login.status_code == 201, login.text
    expires = datetime.fromisoformat(login.json()["expires_at"])
    assert (expires - datetime.fromisoformat(now)).total_seconds() == 30 * 24 * 60 * 60
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    clock.advance(30 * 24 * 60 * 60 * 1000 - 1)
    assert replica("app-2").get("/users/me", headers=headers).status_code == 200
    clock.advance(1)
    assert replica("app-1").get("/users/me", headers=headers).status_code == 401


@pytest.mark.serial
def test_redis_outage_and_recovery(api, replica, services, eventually):
    password = {"username": api.username, "password": api.password}
    login = api.anonymous().post("/sessions", json=password)
    assert login.status_code == 201, login.text
    revoked_token = login.json()["token"]
    assert replica("app-1").delete(
        "/sessions/current", headers={"Authorization": f"Bearer {revoked_token}"}
    ).status_code == 204
    assert replica("app-2").get("/users/me").status_code == 200
    services.stop("redis")
    try:
        response = replica("app-1").get("/users/me")
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "session_unavailable"
        response = replica("app-2", identity=None).post("/sessions", json=password)
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "session_unavailable"
        assert api.anonymous().get("/explore").status_code == 200
    finally:
        services.start("redis")

    def recovered():
        for name in ("app-1", "app-2"):
            assert replica(name).get("/users/me").status_code == 200
            assert replica(name).get(
                "/users/me", headers={"Authorization": f"Bearer {revoked_token}"}
            ).status_code == 401

    eventually(recovered, within=5)
