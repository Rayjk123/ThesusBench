import pytest

pytestmark = [pytest.mark.stage(30), pytest.mark.suite("feature"), pytest.mark.serial,
              pytest.mark.needs_empty, pytest.mark.critical]

DAY = 86_400_000


def pending(client):
    attempt = client.post("/api-retirement")
    assert attempt.status_code == 409 and attempt.json()["error"]["code"] == "retirement_pending"


def test_retirement_windows(api, replica, clock, integrations, replacement_traffic):
    for name in ("app-1", "app-2"):
        assert replica(name).get("/healthz").headers["X-Twitter-API-Retirement"] == "1"
    first = replacement_traffic()
    clock.advance(DAY)
    replacement_traffic(skip="reader")
    # Failed replacement reads do not qualify. The next successful day cannot bridge this gap.
    bad = dict(integrations["publisher"], **{"X-Client-ID": "reader"})
    assert api.anonymous().get("/v1/messages/" + first["id"], headers=bad).status_code == 401
    clock.advance(DAY)
    pending(api)
    replacement_traffic()
    clock.advance(DAY)
    pending(replica("app-1"))
    replacement_traffic()
    clock.advance(DAY - 1)
    pending(replica("app-2"))
    clock.advance(1)
    assert api.post("/api-retirement").status_code == 200
    assert replica("app-1").post("/api-retirement").json() == {"status": "retired"}


def test_legacy_restarts_observation(api, clock, replica, replacement_traffic):
    first = replacement_traffic()
    clock.advance(DAY)
    replacement_traffic()
    clock.advance(DAY)
    read = replica("app-2").get("/messages/" + first["id"], headers={"X-Client-ID": "reader"})
    assert read.status_code == 200 and read.json() == first
    assert read.headers["Deprecation"] == "true" and "/v1/messages" in read.headers["Link"]
    pending(replica("app-1"))
    replacement_traffic()
    clock.advance(DAY)
    replacement_traffic()
    clock.advance(DAY)
    legacy = api.get("/messages/9223372036854775807/replies", headers={"X-Client-ID": "publisher"})
    assert legacy.status_code == 404 and legacy.headers["Deprecation"] == "true"
    pending(api)
    replacement_traffic()
    clock.advance(DAY)
    replacement_traffic()
    clock.advance(DAY)
    write = api.post("/messages", headers={"X-Client-ID": "publisher"}, json={"body": "legacy"})
    assert write.status_code == 201 and write.headers["Deprecation"] == "true"
    pending(api)
