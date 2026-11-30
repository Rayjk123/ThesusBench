import pytest

pytestmark = [pytest.mark.stage(1), pytest.mark.suite("feature")]

FROZEN = "2026-01-05T09:30:00.000Z"


@pytest.mark.serial
def test_created_at_uses_clock(api, clock, unique):
    clock.freeze(FROZEN)
    assert clock.now() == FROZEN
    r = api.post("/messages", json={"body": unique()})
    assert r.json()["created_at"] == FROZEN
    clock.advance(60_000)
    r = api.post("/messages", json={"body": unique()})
    assert r.json()["created_at"] == "2026-01-05T09:31:00.000Z"


@pytest.mark.serial
def test_replica_restart(api, deployment, unique):
    assert deployment.replicas == ["app-1", "app-2"]
    deployment.kill("app-1")
    deployment.start("app-1")
    deployment.wait_healthy(timeout_s=5)
    assert api.post("/messages", json={"body": unique()}).status_code == 201
